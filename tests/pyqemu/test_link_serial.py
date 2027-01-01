#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# The coordinator UART bridge (pyqemu U508, D95 C4 L-B; T4 of
# .agents/knowledge/patterns/cortex-m0-uart-link.md section 8).
#
# pyqemu.link.serial.ChardevUartBridge is the client of one child's
# stock socket chardev and a PEER_FOREIGN peer with one "uart" port.
# Here two fake chardev servers (listening Unix sockets, as a child's
# "-chardev socket,server=on" would be) each get a bridge, and a real
# pyqemu.link.Coordinator links the bridges' ports with
# connect('m0-uart', 'uart', 'dk2-uart7', 'uart').  The cases check the
# byte stream both ways (frames smaller than the stream, and a stream
# over several MAX_STREAM_CHUNK frames); a stalled receiving socket that
# fills the 64 KiB write buffer (dropped_overflow counts, the session
# stays UP, the other direction still flows); the coordinator's own
# drop counters under a small max_queue_bytes; DOWN on chardev EOF with
# the partner's RESET and a reconnect without replay; bridge peer ids
# beside the children's own link= peer ids (a duplicate is REFUSE
# ERR_BUSY); fault injection with pyqemu.link.faults (a lost STREAM_DATA
# shows as an end-to-end byte mismatch); a TCP and a handed-over socket
# chardev; failed starts (REFUSE, no WELCOME, DOWN right after WELCOME)
# and a chardev write error; and the teardown order, with no link
# thread and no descriptor left.  No QEMU is involved.
#
# Usage: test_link_serial.py [--gendir <build>] [--protoc <protoc>]
#        [unittest args]
# Needs the Python protobuf runtime and qemu.qmp, as test_link.py; exits
# 77 (skip) when they or the generated module and protoc are missing.

"""The coordinator UART bridge over stock socket chardevs (pyqemu U508)."""

import argparse
import atexit
import os
import random
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest

sys.dont_write_bytecode = True
SRCDIR = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.realpath(__file__))))
sys.path[:0] = [SRCDIR, os.path.join(SRCDIR, 'python')]

SKIP = 77
WAIT = 5.0
KIB = 1024

# pylint: disable=invalid-name,missing-function-docstring
link = wire = serial = faults = pb = None


def setup(gendir, protoc):
    """Import pyqemu.link and load the schema; return a skip reason (as
    test_link_bridge.py: only the optional prerequisites skip)."""
    # pylint: disable=import-outside-toplevel
    global link, wire, serial, faults, pb  # pylint: disable=global-statement
    try:
        import google.protobuf
    except ImportError as exc:
        return f'no protobuf runtime: {exc}'
    try:
        import qemu.qmp  # noqa: F401  pylint: disable=unused-import
    except ImportError as exc:
        return f'no qemu.qmp for the pyqemu package: {exc}'
    import pyqemu.link as link_mod
    from pyqemu.link import faults as faults_mod
    from pyqemu.link import serial as serial_mod
    from pyqemu.link import wire as wire_mod
    if gendir is None:
        protoc = protoc or shutil.which('protoc')
        if protoc is None:
            return 'no --gendir and no protoc'
        gendir = tempfile.mkdtemp(prefix='pyqemu-u508-gen-')
        atexit.register(shutil.rmtree, gendir)
        subprocess.run([protoc, '-I', SRCDIR, f'--python_out={gendir}',
                        os.path.join(SRCDIR, 'pyqemu', 'link',
                                     'link.proto')], check=True)
    link, wire, serial, faults = link_mod, wire_mod, serial_mod, faults_mod
    pb = link.load_schema(gendir)
    print(f'schema: {pb.__file__}, protobuf {google.protobuf.__version__}',
          file=sys.stderr)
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


def open_fds():
    try:
        return set(os.listdir('/proc/self/fd'))
    except OSError:
        return None


def stream(n, seed):
    return random.Random(seed).randbytes(n)


# -- the fake chardev --------------------------------------------------------

class FakeChardev:
    """
    A stock ``-chardev socket,server=on`` stand-in: a listening Unix
    socket that serves one client at a time.  `accept` takes the
    bridge's connection and starts a reader that collects what the
    bridge writes (``received``) unless paused (`stall`); `send` is the
    guest UART's output; `eof` ends the connection as a child exit
    would.
    """

    def __init__(self, path):
        self.path = path
        self.lsock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.lsock.bind(path)
        self.lsock.listen(4)
        self.conn = None
        self.received = bytearray()
        self.peer_eof = threading.Event()
        self._lock = threading.Lock()
        self._reading = threading.Event()
        self._reading.set()
        self._stop = threading.Event()
        self._thread = None

    def accept(self, timeout=WAIT):
        self.lsock.settimeout(timeout)
        conn, _ = self.lsock.accept()
        conn.settimeout(0.05)
        self.conn = conn
        self.received = bytearray()
        self.peer_eof.clear()
        self._stop.clear()
        self._thread = threading.Thread(target=self._read, daemon=True,
                                        name='fake-chardev')
        self._thread.start()
        return self

    def _read(self):
        conn = self.conn
        while not self._stop.is_set():
            if not self._reading.wait(0.05):
                continue
            try:
                data = conn.recv(65536)
            except socket.timeout:
                continue
            except OSError:
                break
            if not data:
                self.peer_eof.set()
                break
            with self._lock:
                self.received += data

    def got(self):
        with self._lock:
            return bytes(self.received)

    def wait_bytes(self, n, timeout=WAIT):
        return wait_for(lambda: len(self.received) >= n, timeout)

    def stall(self):
        self._reading.clear()

    def resume(self):
        self._reading.set()

    def send(self, data):
        self.conn.settimeout(WAIT)
        try:
            self.conn.sendall(data)
        finally:
            self.conn.settimeout(0.05)

    def _drop_conn(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(WAIT)
            self._thread = None
        if self.conn is not None:
            self.conn.close()
            self.conn = None

    def eof(self):
        """The child's end goes away (EOF at the bridge)."""
        self._drop_conn()

    def close(self):
        self._drop_conn()
        self.lsock.close()      # idempotent
        try:
            os.unlink(self.path)
        except FileNotFoundError:
            pass


class Child:
    """A child's own link session (``Machine.spawn(link=...)``): peer id
    ``m0`` or ``dk2`` with a port of its own, unlinked here."""

    def __init__(self, coord, peer_id):
        c_end, p_end = link.socketpair()
        coord.attach(c_end)
        self.link = link.PeerLink(p_end, peer_id, [
            link.Port('uart0.irq', 'irq', 'out', 1)]).start(WAIT)

    def close(self):
        self.link.close()


# -- the cases ---------------------------------------------------------------

class _Bridges(unittest.TestCase):
    """Two bridges through a real coordinator (setUp, tearDown and
    helpers; no cases)."""

    def coord_kw(self):
        """Extra `Coordinator` arguments."""
        return {}

    def dk2_faults(self):
        """FaultTransport rules of the first dk2 bridge's link, or None."""
        return None

    def dk2_kw(self):
        """Extra arguments of the first dk2 bridge."""
        return {}

    def setUp(self):
        # cleanups run even when setUp fails half way (LIFO: the
        # directory goes last)
        self.tmp = tempfile.mkdtemp(prefix='pyqemu-u508-')
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        os.chmod(self.tmp, 0o700)
        self.downs = []
        self.children = []
        self.bridges = []
        self.srv = {}
        self.dk2_fault = None
        self.coord = link.Coordinator(
            default_deadline_ms=2000,
            on_down=lambda peer, why: self.downs.append((peer, why)),
            **self.coord_kw())
        self.addCleanup(self.close_all)
        self.coord.connect('m0-uart', 'uart', 'dk2-uart7', 'uart')
        for child in ('m0', 'dk2'):
            self.srv[child] = FakeChardev(os.path.join(self.tmp,
                                                       f'{child}.sock'))
        self.m0 = self.bridge('m0-uart', 'm0')
        self.dk2 = self.bridge('dk2-uart7', 'dk2', faults_=self.dk2_faults(),
                               **self.dk2_kw())

    def bridge(self, peer_id, child, faults_=None, tx_faults=None, **kw):
        c_end, b_end = link.socketpair()
        self.coord.attach(c_end)
        if faults_ or tx_faults:
            b_end = faults.FaultTransport(b_end, (faults_ or []) +
                                          (tx_faults or []), pb=pb)
            if child == 'dk2':
                self.dk2_fault = b_end
        br = serial.ChardevUartBridge(b_end, peer_id, self.srv[child].path,
                                      **kw)
        self.bridges.append(br)
        br.start(WAIT)
        self.srv[child].accept()
        return br

    def close_all(self):
        """The owner's order: bridges, then the children, then the
        coordinator (idempotent)."""
        for br in self.bridges:
            br.close()
        for child in self.children:
            child.close()
        for srv in self.srv.values():
            srv.close()
        self.coord.close()

    def tearDown(self):
        self.close_all()
        self.assertTrue(wait_for(lambda: not link_threads()),
                        f'threads left: {link_threads()}')
        for br in self.bridges:
            self.check_invariants(br)

    def check_invariants(self, br):
        c = br.counters()
        self.assertEqual(c['from_link'], c['to_chardev'] +
                         c['dropped_overflow'] + c['dropped_closed'] +
                         c['buffered'], c)
        self.assertEqual(c['from_chardev'], c['to_link'] + c['unsent'], c)

    def settled(self, br):
        """The write buffer of ``br`` is empty."""
        return wait_for(lambda: br.counters()['buffered'] == 0)

    def replace(self, peer_id, child, **kw):
        """End a bridge's session and its chardev connection, then make
        a new bridge (a new session) for the same child."""
        old = self.m0 if child == 'm0' else self.dk2
        old.close()
        self.srv[child].eof()
        self.assertTrue(wait_for(lambda: self.coord.session(peer_id)
                                 is None))
        new = self.bridge(peer_id, child, **kw)
        if child == 'm0':
            self.m0 = new
        else:
            self.dk2 = new
        return new


class UartBridge(_Bridges):
    """The data path, the overflow rule and the session lifecycle."""

    # -- data -------------------------------------------------------------

    def test_stream_both_ways(self):
        """Frames smaller than the stream: 4 KiB reads of 300 KiB one
        way and 200 KiB the other, concurrently, arrive intact.  Each
        receiving buffer holds the whole stream, so no overflow is
        possible however slowly the fake chardevs read (the overflow
        rule is test_stall_overflow's)."""
        dk2 = self.replace('dk2-uart7', 'dk2', buffer_bytes=1024 * KIB)
        m0 = self.replace('m0-uart', 'm0', buffer_bytes=1024 * KIB)
        srv = self.srv
        self.assertEqual(m0.bound, {'uart': 1})
        self.assertEqual(m0.link.caps, {'port.stream': 1})
        self.assertEqual(self.coord.wait_peer('m0-uart').peer_kind,
                         'PEER_FOREIGN')
        up, down = stream(300 * KIB, 1), stream(200 * KIB, 2)
        sender = threading.Thread(target=srv['dk2'].send, args=(down,))
        sender.start()
        srv['m0'].send(up)
        sender.join(WAIT)
        self.assertTrue(srv['dk2'].wait_bytes(len(up), 3 * WAIT))
        self.assertTrue(srv['m0'].wait_bytes(len(down), 3 * WAIT))
        self.assertEqual(srv['dk2'].got(), up)
        self.assertEqual(srv['m0'].got(), down)
        for src, dst, n in ((m0, dk2, len(up)), (dk2, m0, len(down))):
            self.assertTrue(self.settled(dst))
            # the source counts after its send returns: wait for it
            self.assertTrue(wait_for(lambda s=src, n=n:
                                     s.counters()['to_link'] == n))
            cs, cd = src.counters(), dst.counters()
            self.assertEqual((cs['from_chardev'], cs['to_link'],
                              cs['unsent']), (n, n, 0))
            self.assertEqual((cd['from_link'], cd['to_chardev'],
                              cd['dropped_overflow']), (n, n, 0))
            self.assertEqual(cs['to_link_events'], cd['from_link_events'])
            # at most read_bytes per event, so several events
            self.assertGreaterEqual(cs['to_link_events'],
                                    n // serial.DEFAULT_READ_BYTES)
        self.assertFalse(m0.is_down or dk2.is_down)
        for peer in ('m0-uart', 'dk2-uart7'):
            stats = self.coord.session(peer).stats
            self.assertEqual((stats['dropped'], stats['backpressure']),
                             (0, 0))

    def test_max_stream_chunks(self):
        """A stream over several MAX_STREAM_CHUNK events: a bridge that
        reads up to the cap sends events of at most the cap, and the
        stream arrives intact."""
        big = 4 * wire.MAX_STREAM_CHUNK
        dk2 = self.replace('dk2-uart7', 'dk2', buffer_bytes=big)
        m0 = self.replace('m0-uart', 'm0', read_bytes=wire.MAX_STREAM_CHUNK,
                          tx_faults=[faults.Fault('delay', 'tx',
                                                  'MSG_STREAM_DATA',
                                                  count=1, delay=0.2)])
        sizes = []
        port = dk2.link.ports['uart']
        handler = port.event

        def event(data, vtime_ns):
            sizes.append(len(data))
            return handler(data, vtime_ns)
        port.event = event
        # the first event is held 0.2 s, so the chardev socket fills
        # and the next reads are large
        data = stream(2 * wire.MAX_STREAM_CHUNK + 1000, 3)
        self.srv['m0'].send(data)
        self.assertTrue(self.srv['dk2'].wait_bytes(len(data)))
        self.assertEqual(self.srv['dk2'].got(), data)
        self.assertEqual(sum(sizes), len(data))
        self.assertLessEqual(max(sizes), wire.MAX_STREAM_CHUNK)
        self.assertGreaterEqual(len(sizes), 3)
        self.assertGreater(max(sizes), serial.DEFAULT_READ_BYTES)
        self.assertEqual(m0.counters()['to_link_events'], len(sizes))
        self.assertEqual(dk2.dropped_overflow, 0)
        ends = link.socketpair()
        with self.assertRaises(ValueError):
            serial.ChardevUartBridge(ends[0], 'x', 'p',
                                     read_bytes=wire.MAX_STREAM_CHUNK + 1)
        for end in ends:
            end.close()

    def test_stall_overflow(self):
        """A stalled receiving socket fills the 64 KiB buffer: bytes are
        dropped and counted, the session stays UP, the other direction
        keeps flowing, and the drop is visible end to end."""
        m0, dk2, srv = self.m0, self.dk2, self.srv
        srv['dk2'].stall()
        sent = bytearray()
        end = time.monotonic() + 10
        n = 0
        while dk2.dropped_overflow == 0 and time.monotonic() < end and \
                len(sent) < 16 * 1024 * KIB:
            chunk = stream(64 * KIB, 100 + n)
            n += 1
            srv['m0'].send(chunk)
            sent += chunk
        self.assertGreater(dk2.dropped_overflow, 0)
        self.assertTrue(wait_for(lambda: dk2.counters()['from_link'] ==
                                 len(sent)))
        c = dk2.counters()
        self.assertEqual(c['buffered'], serial.DEFAULT_BUFFER_BYTES)
        self.assertEqual(c['buffered_max'], serial.DEFAULT_BUFFER_BYTES)
        self.assertGreater(c['overflow_events'], 0)
        self.assertFalse(dk2.is_down or m0.is_down)
        # the reverse direction still flows while dk2's socket stalls
        srv['dk2'].send(b'reverse\n')
        self.assertTrue(srv['m0'].wait_bytes(8))
        self.assertEqual(srv['m0'].got(), b'reverse\n')
        # more data is still accepted into the (full) buffer and dropped
        srv['m0'].send(b'z' * 100)
        self.assertTrue(wait_for(lambda: dk2.counters()['from_link'] ==
                                 len(sent) + 100))
        # the child reads again: it gets what was written, the rest is
        # the drop, and the totals disagree with what m0 sent
        srv['dk2'].resume()
        self.assertTrue(self.settled(dk2))
        c = dk2.counters()
        self.assertTrue(srv['dk2'].wait_bytes(c['to_chardev']))
        got = srv['dk2'].got()
        self.assertEqual(len(got), c['to_chardev'])
        self.assertEqual(len(got) + c['dropped_overflow'], len(sent) + 100)
        self.assertNotEqual(got, bytes(sent) + b'z' * 100)
        # the bytes kept are in order: the first ones are m0's first
        self.assertEqual(got[:4096], bytes(sent[:4096]))
        self.assertEqual(self.coord.session('m0-uart').stats['dropped'], 0)
        self.assertFalse(dk2.is_down or m0.is_down)

    # -- lifecycle --------------------------------------------------------

    def test_chardev_eof_down_partner_reset(self):
        """EOF at m0's chardev: m0's bridge goes DOWN with a BYE, dk2's
        bridge gets the partner RESET and stays up; a new bridge for m0
        is a new session and replays nothing."""
        m0, dk2, srv = self.m0, self.dk2, self.srv
        srv['m0'].send(b'before\n')
        self.assertTrue(srv['dk2'].wait_bytes(7))
        srv['m0'].eof()
        self.assertTrue(m0.wait_down(WAIT))
        self.assertEqual(m0.stop_reason, 'chardev EOF')
        self.assertTrue(wait_for(lambda: self.downs))
        self.assertEqual(self.downs[0][0], 'm0-uart')
        self.assertIn('chardev EOF', self.downs[0][1])
        self.assertTrue(wait_for(lambda: dk2.counters()['partner_resets']
                                 == 1))
        self.assertTrue(dk2.last_reset.startswith(
            'partner m0-uart/uart down'), dk2.last_reset)
        self.assertTrue(wait_for(lambda: not [
            t for t in link_threads() if t.name.startswith('link-m0-uart')]))
        self.assertIsNone(m0._sock)  # pylint: disable=protected-access
        # the run continues: dk2's bytes are dropped at the coordinator
        srv['dk2'].send(b'lost\n')
        self.assertTrue(wait_for(lambda: self.coord.session(
            'dk2-uart7').stats['dropped'] == 1))
        self.assertFalse(dk2.is_down)
        # a reconnect: a new bridge, a new session, nothing replayed
        m0b = self.bridge('m0-uart', 'm0')
        self.assertTrue(wait_for(lambda: dk2.counters()['partner_resets']
                                 == 2))
        self.assertIn('reconnect', dk2.last_reset)
        srv['dk2'].send(b'after\n')
        self.assertTrue(srv['m0'].wait_bytes(6))
        self.assertEqual(srv['m0'].got(), b'after\n')
        srv['m0'].send(b'again\n')
        self.assertTrue(srv['dk2'].wait_bytes(13))
        self.assertEqual(srv['dk2'].got(), b'before\nagain\n')
        self.assertEqual(m0b.counters()['from_link'], 6)

    def test_bye_and_link_down(self):
        """bye() from the owner takes the session DOWN and disconnects
        the chardev; a coordinator that closes takes the other bridge
        DOWN and disconnects its chardev too."""
        self.m0.bye('run over')
        self.assertEqual(self.m0.stop_reason, 'bye: run over')
        self.assertTrue(self.srv['m0'].peer_eof.wait(WAIT))
        self.assertTrue(wait_for(lambda: self.downs))
        self.assertIn('run over', self.downs[0][1])
        self.coord.close('end of run')
        self.assertTrue(self.dk2.wait_down(WAIT))
        self.assertEqual(self.dk2.down_reason, 'bye received: end of run')
        self.assertTrue(self.srv['dk2'].peer_eof.wait(WAIT))
        self.assertTrue(wait_for(lambda: not link_threads()))

    def test_peer_ids_beside_children(self):
        """The children hold 'm0' and 'dk2' (their own link=); a bridge
        reusing a child's id is REFUSE ERR_BUSY and leaves no connection;
        the distinct bridge ids of setUp work beside them."""
        self.children = [Child(self.coord, 'm0'), Child(self.coord, 'dk2')]
        path = os.path.join(self.tmp, 'dup.sock')
        dup = FakeChardev(path)
        self.srv['dup'] = dup
        c_end, b_end = link.socketpair()
        self.coord.attach(c_end)
        other = serial.ChardevUartBridge(b_end, 'm0', path)
        with self.assertRaises(link.Refused) as ctx:
            other.start(WAIT)
        self.assertEqual(ctx.exception.code, 'ERR_BUSY')
        # a failed start leaves no session thread and no chardev thread
        # pylint: disable-next=protected-access
        self.assertFalse([t for t in other.link._threads if t.is_alive()])
        self.assertTrue(other.is_down)
        self.assertIsNone(other._sock)  # pylint: disable=protected-access
        other.close()
        dup.accept()
        self.assertTrue(dup.peer_eof.wait(WAIT))
        self.assertIsNone(other._sock)  # pylint: disable=protected-access
        self.srv['m0'].send(b'PING a\n')
        self.assertTrue(self.srv['dk2'].wait_bytes(7))
        self.assertEqual(sorted(self.coord._peers),  # pylint: disable=W0212
                         ['dk2', 'dk2-uart7', 'm0', 'm0-uart'])

    def test_bad_arguments(self):
        end, other = link.socketpair()
        with self.assertRaises(ValueError):
            serial.ChardevUartBridge(end, 'x', ('192.0.2.1', 4000))
        with self.assertRaises(ValueError):
            serial.ChardevUartBridge(end, 'x', ('127.0.0.1', 0))
        with self.assertRaises(TypeError):
            serial.ChardevUartBridge(end, 'x', 17)
        with self.assertRaises(ValueError):
            serial.ChardevUartBridge(end, 'x', 'p', buffer_bytes=0)
        # a chardev that does not listen: OSError, no session
        br = serial.ChardevUartBridge(end, 'x',
                                      os.path.join(self.tmp, 'none.sock'))
        with self.assertRaises(OSError):
            br.start(WAIT)
        br.close()
        end.close()
        other.close()

    def test_tcp_loopback(self):
        """A TCP chardev on loopback."""
        lsock = socket.create_server(('127.0.0.1', 0))
        try:
            self.m0.close()
            self.assertTrue(wait_for(lambda: self.coord.session('m0-uart')
                                     is None))
            c_end, b_end = link.socketpair()
            self.coord.attach(c_end)
            br = serial.ChardevUartBridge(b_end, 'm0-uart',
                                          lsock.getsockname())
            self.bridges.append(br)
            br.start(WAIT)
            lsock.settimeout(WAIT)
            conn, _ = lsock.accept()
            with conn:
                conn.sendall(b'over tcp\n')
                self.assertTrue(self.srv['dk2'].wait_bytes(9))
                self.assertEqual(self.srv['dk2'].got(), b'over tcp\n')
                self.srv['dk2'].send(b'back\n')
                conn.settimeout(WAIT)
                self.assertEqual(conn.recv(64), b'back\n')
        finally:
            lsock.close()

    def test_socket_chardev(self):
        """A connected stream socket as the chardev: the bridge takes it
        over; a datagram socket is refused; a socket handed over and
        closed before start is closed with the bridge."""
        mine, theirs = socket.socketpair()
        self.dk2.close()
        self.assertTrue(wait_for(lambda: self.coord.session('dk2-uart7')
                                 is None))
        c_end, b_end = link.socketpair()
        self.coord.attach(c_end)
        br = serial.ChardevUartBridge(b_end, 'dk2-uart7', theirs)
        self.bridges.append(br)
        br.start(WAIT)
        with mine:
            mine.settimeout(WAIT)
            self.srv['m0'].send(b'to socket\n')
            self.assertEqual(mine.recv(64), b'to socket\n')
            mine.sendall(b'from socket\n')
            self.assertTrue(self.srv['m0'].wait_bytes(12))
            self.assertEqual(self.srv['m0'].got(), b'from socket\n')
        self.assertTrue(br.wait_down(WAIT))
        self.assertEqual(br.stop_reason, 'chardev EOF')
        self.assertTrue(wait_for(lambda: theirs.fileno() == -1))
        # a datagram socket is no byte stream
        d1, d2 = socket.socketpair(type=socket.SOCK_DGRAM)
        ends = link.socketpair()
        try:
            with self.assertRaises(ValueError):
                serial.ChardevUartBridge(ends[0], 'x', d1)
            # closed before start: the handed-over socket is closed
            s1, s2 = socket.socketpair()
            unstarted = serial.ChardevUartBridge(ends[0], 'x', s1)
            unstarted.close()
            self.assertEqual(s1.fileno(), -1)
            s2.close()
            with self.assertRaises(link.LinkDown):
                unstarted.start(WAIT)
        finally:
            for sock in (d1, d2) + ends:
                sock.close()

    def test_start_timeout(self):
        """No WELCOME: LinkTimeout, and nothing is left (no thread, the
        chardev connection closed)."""
        a, b = link.socketpair()     # nobody answers on a
        br = serial.ChardevUartBridge(b, 'lonely', self.srv['m0'].path)
        try:
            with self.assertRaises(link.LinkTimeout):
                br.start(0.2)
            self.assertTrue(br.is_down)
            self.assertIsNone(br._sock)  # pylint: disable=protected-access
            self.assertFalse([t for t in link_threads()
                              if t.name.startswith('link-lonely')])
            self.assertTrue(br.stop_reason.startswith('link down: '),
                            br.stop_reason)
        finally:
            br.close()
            a.close()

    def test_write_error(self):
        """The child stops reading for good (its end shut for reading):
        the bridge's write fails, it goes DOWN with a BYE and the
        partner gets the RESET."""
        srv = self.srv['dk2']
        srv.stall()
        srv.conn.shutdown(socket.SHUT_RD)
        self.srv['m0'].send(b'x' * 100)
        self.assertTrue(self.dk2.wait_down(WAIT))
        self.assertTrue(self.dk2.stop_reason.startswith(
            'chardev write error: '), self.dk2.stop_reason)
        self.assertTrue(wait_for(lambda: self.m0.counters()
                                 ['partner_resets'] == 1))
        self.assertFalse(self.m0.is_down)
        c = self.dk2.counters()
        self.assertEqual(c['to_chardev'], 0)
        self.assertEqual(c['dropped_closed'], 100)


class CoordinatorDrops(_Bridges):
    """A small coordinator max_queue_bytes and a dk2 bridge whose link
    reader stalls once: the coordinator drops events and counts them
    (source 'dropped', target 'backpressure'); the byte totals show
    it."""

    def coord_kw(self):
        # the smallest queue the coordinator takes
        return {'max_queue_bytes': wire.MAX_FRAME + 4}

    def dk2_faults(self):
        return [faults.Fault('delay', 'rx', 'MSG_STREAM_DATA', count=1,
                             delay=1.5)]

    def dk2_kw(self):
        # after the stall the coordinator's queue and the socket arrive
        # at once: a buffer for all of it keeps this case to the
        # coordinator's drops (the bridge's own are test_stall_overflow)
        return {'buffer_bytes': 8 * 1024 * KIB}

    def test_coordinator_drops(self):
        m0, dk2, srv = self.m0, self.dk2, self.srv
        src = self.coord.session('m0-uart')
        dst = self.coord.session('dk2-uart7')
        data = stream(4 * 1024 * KIB, 7)
        srv['m0'].send(data)
        self.assertTrue(wait_for(lambda: m0.counters()['to_link'] ==
                                 len(data)))

        # every event m0 sent is delivered to dk2 or dropped by the
        # coordinator, once the stall is over and the queues drained
        def accounted():
            return m0.counters()['to_link_events'] == \
                dk2.counters()['from_link_events'] + src.stats['dropped']
        self.assertTrue(wait_for(accounted, 3 * WAIT))
        self.assertGreater(src.stats['dropped'], 0)
        self.assertGreater(dst.stats['backpressure'], 0)
        self.assertTrue(self.settled(dk2))
        self.assertTrue(wait_for(
            lambda: len(srv['dk2'].got()) == dk2.counters()['to_chardev']))
        # what the coordinator dropped is missing end to end
        c = dk2.counters()
        self.assertEqual(c['dropped_overflow'], 0)
        self.assertLess(c['from_link'], len(data))
        self.assertLess(len(srv['dk2'].got()), len(data))
        self.assertFalse(m0.is_down or dk2.is_down)


class FaultInjection(_Bridges):
    """pyqemu.link.faults on the bridges' link transports."""

    def test_tampered_port_is_a_silent_drop(self):
        """One STREAM_DATA of m0 addressed to an unbound port id: the
        coordinator drops and counts it, the sessions stay UP, and the
        byte totals differ end to end."""
        def misroute(env):
            env.port = 99
        m0 = self.replace('m0-uart', 'm0', tx_faults=[faults.Fault(
            'tamper', 'tx', 'MSG_STREAM_DATA', skip=1, edit=misroute)])
        lines = [f'line {i}\n'.encode() for i in range(3)]
        for line in lines:
            self.srv['m0'].send(line)
            self.assertTrue(wait_for(lambda: m0.counters()['to_link_events']
                                     == lines.index(line) + 1))
        self.assertTrue(wait_for(lambda: self.coord.session('m0-uart')
                                 .stats['dropped'] == 1))
        self.assertTrue(self.srv['dk2'].wait_bytes(len(lines[0] +
                                                       lines[2])))
        self.assertEqual(self.srv['dk2'].got(), lines[0] + lines[2])
        self.assertEqual(m0.counters()['to_link'] -
                         self.dk2.counters()['from_link'], len(lines[1]))
        self.assertFalse(m0.is_down or self.dk2.is_down)

    def test_dropped_frame(self):
        """A STREAM_DATA lost on dk2's link: the byte totals differ and
        the seq gap takes dk2's bridge DOWN (section 10); m0's bridge
        gets the partner RESET and stays up."""
        dk2 = self.replace('dk2-uart7', 'dk2', faults_=[faults.Fault(
            'drop', 'rx', 'MSG_STREAM_DATA', skip=1)])
        m0 = self.m0
        # m0 saw dk2's first session go down and the new one reconnect
        self.assertTrue(wait_for(lambda: m0.counters()['partner_resets']
                                 == 2))
        self.srv['m0'].send(b'one\n')
        self.assertTrue(self.srv['dk2'].wait_bytes(4))
        self.srv['m0'].send(b'two\n')      # lost
        self.assertTrue(wait_for(lambda: m0.counters()['to_link'] == 8))
        self.srv['m0'].send(b'three\n')    # shows the gap
        self.assertTrue(dk2.wait_down(WAIT))
        self.assertIn('seq gap', dk2.down_reason)
        self.assertIn(('rx', 'drop', 'MSG_STREAM_DATA'),
                      [entry[:3] for entry in self.dk2_fault.log])
        self.assertEqual(self.srv['dk2'].got(), b'one\n')
        self.assertTrue(self.srv['dk2'].peer_eof.wait(WAIT))
        self.assertTrue(wait_for(lambda: m0.counters()['to_link'] == 14))
        self.assertEqual(dk2.counters()['from_link'], 4)
        self.assertTrue(wait_for(lambda: m0.counters()['partner_resets']
                                 == 3))
        self.assertIn('partner dk2-uart7/uart down', m0.last_reset)
        self.assertFalse(m0.is_down)


class StartRaces(unittest.TestCase):
    """The session ends as it starts, against a hand-driven
    coordinator end: whichever of `start` and the DOWN wins, nothing is
    left behind."""

    def test_down_right_after_welcome(self):
        tmp = tempfile.mkdtemp(prefix='pyqemu-u508-')
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        srv = FakeChardev(os.path.join(tmp, 'c.sock'))
        self.addCleanup(srv.close)
        raw, b = socket.socketpair()
        self.addCleanup(raw.close)
        br = serial.ChardevUartBridge(
            link.SocketTransport(b, private=True), 'quick', srv.path,
            heartbeat_ms=0)
        self.addCleanup(br.close)
        out = {}

        def run():
            try:
                br.start(WAIT)
            except Exception as exc:  # pylint: disable=broad-except
                out['exc'] = exc
        thread = threading.Thread(target=run)
        thread.start()
        raw.settimeout(WAIT)

        def recv(n):
            return raw.recv(n, socket.MSG_WAITALL)
        hello, _ = wire.decode(pb, recv)
        self.assertEqual(hello.type, pb.MSG_HELLO)
        ports, _ = wire.decode(pb, recv)
        self.assertEqual([(d.name, d.kind) for d in ports.ports.decls],
                         [('uart', pb.PORT_UART)])
        welcome = wire.make(pb, 'MSG_WELCOME')
        welcome.seq = 1
        welcome.welcome.major = 1
        wire.add_caps(welcome.welcome.caps, serial.UART_CAPS)
        welcome.welcome.ports.add(name='uart', kind=pb.PORT_UART, id=1)
        bye = wire.make(pb, 'MSG_BYE')
        bye.seq = 2
        bye.bye.reason = 'gone'
        # one write: the BYE is read right behind the WELCOME
        raw.sendall(wire.encode(welcome) + wire.encode(bye))
        thread.join(WAIT)
        self.assertFalse(thread.is_alive())
        exc = out.get('exc')
        self.assertTrue(exc is None or isinstance(exc, link.LinkDown),
                        repr(exc))
        self.assertTrue(br.wait_down(WAIT))
        # the DOWN hook runs just after the session is marked DOWN
        self.assertTrue(wait_for(lambda: br.stop_reason is not None))
        # 'link down: ...' or, when start saw the DOWN first,
        # 'start failed: LinkDown(...)'
        self.assertIn('bye received: gone', br.stop_reason)
        self.assertTrue(wait_for(lambda: not link_threads()),
                        f'threads left: {link_threads()}')
        self.assertTrue(wait_for(
            lambda: br._sock is None))  # pylint: disable=W0212
        srv.accept()
        self.assertTrue(srv.peer_eof.wait(WAIT))


class Teardown(unittest.TestCase):
    """Bridges first, then the children: no link thread, no chardev
    connection and no descriptor is left."""

    def test_order(self):
        before = open_fds()
        # the cleanups (idempotent) also run when a step fails
        tmp = tempfile.mkdtemp(prefix='pyqemu-u508-')
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        coord = link.Coordinator()
        self.addCleanup(coord.close)
        coord.connect('m0-uart', 'uart', 'dk2-uart7', 'uart')
        srv = []
        for name in ('m0', 'dk2'):
            srv.append(FakeChardev(os.path.join(tmp, f'{name}.sock')))
            self.addCleanup(srv[-1].close)
        bridges = []
        for peer, s in zip(('m0-uart', 'dk2-uart7'), srv):
            c_end, b_end = link.socketpair()
            coord.attach(c_end)
            br = serial.ChardevUartBridge(b_end, peer, s.path)
            self.addCleanup(br.close)
            bridges.append(br.start(WAIT))
            s.accept()
        srv[0].send(b'x' * 1000)
        self.assertTrue(srv[1].wait_bytes(1000))
        for br in bridges:
            br.close()
            br.close()      # idempotent
        for s in srv:
            self.assertTrue(s.peer_eof.wait(WAIT))
            s.close()
        coord.close()
        self.assertTrue(wait_for(lambda: not link_threads()),
                        f'threads left: {link_threads()}')
        if before is not None:
            self.assertTrue(wait_for(lambda: open_fds() <= before),
                            f'descriptors left: {open_fds() - before}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--gendir', help='protoc --python_out directory')
    parser.add_argument('--protoc', help='protoc to generate the schema')
    args, rest = parser.parse_known_args()
    reason = setup(args.gendir, args.protoc)
    if reason:
        print(f'SKIP: {reason}', file=sys.stderr)
        sys.exit(SKIP)
    unittest.main(argv=[sys.argv[0]] + rest, verbosity=2)


if __name__ == '__main__':
    main()
