#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# The E3 eth endpoint (pyqemu U329; D49, D51-D56): the x-pyqemu-link
# netdev of a stock qemu-system-arm, built with --enable-pyqemu-link,
# as a peer of the pyqemu link coordinator in this process.
#
# No guest: the machine is "none", and a hub joins the x-pyqemu-link
# netdev to a "stream" netdev whose other end is this test, so a frame
# the test writes to the stream socket is a frame the guest side sends
# (TX) and a frame the x-pyqemu-link netdev hands to the net layer comes
# out of the stream socket (RX).
#
# - options: -netdev help, the D51 option checks, the unstable feature;
# - a session with the real Coordinator (performance mode) and a Python
#   stub peer: the handshake (PEER_QEMU, only port.stream, an inout
#   PORT_ETH port), TX and RX frames byte for byte, the originator's
#   QEMU_CLOCK_VIRTUAL stamps, lateness and the advisory CLOCK, the
#   heartbeat, RX backpressure while the VM is stopped (a bounded queue,
#   drops counted, PING still answered), teardown with BYE;
# - an Ethernet segment (P2 EthSegment) with the netdev and a stub;
# - advisory only under a clock-synchronized coordinator: admitted,
#   never claimed, no time.lockstep; an unbound port drops TX frames;
# - token authentication through -object secret, and a refusal;
# - wire conformance against a raw peer written with the Python
#   protobuf runtime: the HELLO and PORTS frames, ERROR for unserved
#   requests and no answer to events, duplicates, oversize and malformed
#   events, TX backpressure toward a peer that does not read (drops,
#   contiguous seq, QEMU stays responsive), a framing fault, a seq gap
#   and the heartbeat each ending the session, and a reconnecting
#   chardev starting a new session from seq 1.
#
# Needs the protobuf runtime and the generated schema module (meson
# passes --gendir) and exits 77 (skip) without them, like pyqemu-link.
#
# Usage: test_link_netdev.py --binary <qemu-system-arm> [--gendir <build>]
#                            [unittest args]

"""The x-pyqemu-link netdev, E3 (pyqemu U329)."""

import argparse
import json
import os
import queue
import re
import shutil
import socket
import struct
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
WAIT = 10.0
NET_BUFSIZE = 4096 + 65536
RX_INFLIGHT_MAX = 64

# pylint: disable=invalid-name,missing-function-docstring
# pylint: disable=protected-access,too-many-public-methods
link = wire = pb = sync = None
BINARY = None


def setup(gendir):
    """Import pyqemu.link and load the schema; return a skip reason."""
    # pylint: disable=import-outside-toplevel,global-statement
    global link, wire, pb, sync
    try:
        import google.protobuf  # noqa: F401  pylint: disable=unused-import
    except ImportError as exc:
        return f'no protobuf runtime: {exc}'
    try:
        import qemu.qmp  # noqa: F401  pylint: disable=unused-import
    except ImportError as exc:
        return f'no qemu.qmp for the pyqemu package: {exc}'
    if gendir is None:
        return 'no --gendir'
    import pyqemu.link as link_mod
    import pyqemu.sync as sync_mod
    from pyqemu.link import wire as wire_mod
    link, wire, sync = link_mod, wire_mod, sync_mod
    pb = link.load_schema(gendir)
    return None


def wait_for(predicate, timeout=WAIT, step=0.01):
    end = time.monotonic() + timeout
    while True:
        value = predicate()
        if value:
            return value
        if time.monotonic() > end:
            return value
        time.sleep(step)


def frame(dst, src, index, size=60):
    """An Ethernet frame carrying ``index``."""
    data = dst + src + b'\x88\xb5' + struct.pack('>I', index)
    return data + bytes(max(0, size - len(data)))


BCAST = b'\xff' * 6
MAC_Q = bytes([0x52, 0x54, 0, 0x12, 0x34, 0x56])
MAC_S = bytes([0x52, 0x54, 0, 0xab, 0xcd, 0xef])


class Qmp:
    """
    A minimal synchronous QMP client (events are skipped) on a socket
    QEMU connected to.

    QEMU is the socket client (``server=off``): it connects while it
    creates the chardev, before the monitor attaches, so the greeting
    is the first message.  With QEMU as the server, a client that
    connected during startup could receive an event (the RESUME at the
    end of startup) before the greeting: the monitor's command table
    was unset until its first CHR_EVENT_OPENED, so events were not held
    back.  The event was read as the greeting and the real greeting
    arrived where the qmp_capabilities answer was expected.  The
    monitor now starts in capabilities negotiation mode; the test keeps
    QEMU as the client and checks that the first message is the
    greeting.
    """

    def __init__(self, sock):
        self.sock = sock
        self.sock.settimeout(WAIT)
        self.buf = b''
        greeting = self._read()
        if 'QMP' not in greeting:
            raise RuntimeError(f'no QMP greeting: {greeting!r}')
        self.cmd('qmp_capabilities')

    def _read(self):
        while b'\n' not in self.buf:
            data = self.sock.recv(65536)
            if not data:
                raise EOFError('QMP closed')
            self.buf += data
        line, self.buf = self.buf.split(b'\n', 1)
        return json.loads(line)

    def cmd(self, name, **args):
        self.sock.sendall(json.dumps({'execute': name,
                                      'arguments': args}).encode() + b'\n')
        while True:
            msg = self._read()
            if 'event' in msg:
                continue
            if 'error' in msg:
                raise RuntimeError(f'{name}: {msg["error"]}')
            if 'return' not in msg:
                raise RuntimeError(f'{name}: unexpected QMP message {msg!r}')
            return msg['return']

    def hmp(self, line):
        return self.cmd('human-monitor-command', **{'command-line': line})

    def close(self):
        self.sock.close()


class StreamEnd:
    """This test's end of the "stream" netdev: [u32 BE len][frame]."""

    def __init__(self, listener):
        listener.settimeout(WAIT)
        self.sock, _ = listener.accept()
        self.sock.settimeout(WAIT)
        self.buf = b''

    def send(self, data):
        self.sock.sendall(struct.pack('>I', len(data)) + data)

    def recv(self, timeout=WAIT):
        self.sock.settimeout(timeout)
        while True:
            if len(self.buf) >= 4:
                (n,) = struct.unpack('>I', self.buf[:4])
                if len(self.buf) >= 4 + n:
                    data = self.buf[4:4 + n]
                    self.buf = self.buf[4 + n:]
                    return data
            chunk = self.sock.recv(1 << 20)
            if not chunk:
                raise EOFError('stream closed')
            self.buf += chunk

    def none_within(self, timeout):
        try:
            data = self.recv(timeout)
        except socket.timeout:
            return True
        raise AssertionError(f'unexpected frame {data[:16].hex()}')

    def close(self):
        self.sock.close()


class Qemu:
    """A stock qemu-system-arm with the x-pyqemu-link netdev n0 on hub 0
    and a stream netdev s0 whose server is this test."""

    def __init__(self, tmp, chardev, netdev, extra=(), stream=True):
        self.tmp = tmp
        self.qmp_path = os.path.join(tmp, 'qmp.sock')
        qmp_listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        qmp_listener.bind(self.qmp_path)
        qmp_listener.listen(1)
        qmp_listener.settimeout(0.05)
        args = [BINARY, '-M', 'none', '-nodefaults', '-display', 'none',
                '-chardev', f'socket,id=qmp,path={self.qmp_path},server=off',
                '-mon', 'chardev=qmp,mode=control',
                '-chardev', chardev,
                '-netdev', netdev,
                '-netdev', 'hubport,id=h0,hubid=0,netdev=n0']
        self.stream = None
        listener = None
        if stream:
            path = os.path.join(tmp, 'stream.sock')
            listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            listener.bind(path)
            listener.listen(1)
            args += ['-netdev', f'stream,id=s0,server=off,addr.type=unix,'
                     f'addr.path={path}',
                     '-netdev', 'hubport,id=h1,hubid=0,netdev=s0']
        args += list(extra)
        self.start_ns = time.monotonic_ns()
        self.log_path = os.path.join(tmp, 'qemu.log')
        # pylint: disable-next=consider-using-with
        self.log = open(self.log_path, 'wb')
        self.proc = subprocess.Popen(args, stdin=subprocess.DEVNULL,
                                     stdout=self.log, stderr=self.log)
        try:
            end = time.monotonic() + WAIT
            conn = None
            while conn is None:
                if self.proc.poll() is not None:
                    raise RuntimeError(f'qemu exited: {self.output()}')
                if time.monotonic() > end:
                    raise RuntimeError('qemu did not connect its monitor')
                try:
                    conn, _ = qmp_listener.accept()
                except socket.timeout:
                    pass
            self.qmp = Qmp(conn)
            if listener is not None:
                self.stream = StreamEnd(listener)
        except BaseException:
            self.proc.kill()
            self.proc.wait()
            raise
        finally:
            qmp_listener.close()
            if listener is not None:
                listener.close()

    def output(self):
        if not self.log.closed:
            self.log.flush()
        with open(self.log_path, 'rb') as f:
            return f.read().decode(errors='replace')

    def info(self, name='n0'):
        """The counters of the x-pyqemu-link netdev from info network."""
        text = self.qmp.hmp('info network')
        m = re.search(rf'{name}: index=\d+,type=x-pyqemu-link,(.*)', text)
        assert m, text
        out = {}
        for item in m.group(1).strip().split(' '):
            key, _, value = item.partition('=')
            out[key] = int(value) if value.isdigit() else value
        return out

    def wait_info(self, predicate, timeout=WAIT):
        last = {}

        def check():
            last.update(self.info())
            return predicate(last)
        assert wait_for(check, timeout, 0.05), last
        return last

    def quit(self):
        try:
            self.qmp.cmd('quit')
        except (EOFError, OSError):
            pass
        try:
            return self.proc.wait(WAIT)
        finally:
            self.close()

    def close(self):
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()
        for obj in (getattr(self, 'qmp', None), self.stream):
            if obj is not None:
                obj.close()
        self.log.close()


class Station:
    """A stub peer's eth port: records (data, vtime_ns) of each event."""

    def __init__(self):
        self.got = queue.Queue()

    def event(self, data, vtime_ns):
        self.got.put((bytes(data), vtime_ns))

    def get(self, timeout=WAIT):
        return self.got.get(timeout=timeout)


class Base(unittest.TestCase):
    """A temporary directory and the binary; skipped without the
    schema."""

    def setUp(self):
        if link is None:
            self.skipTest('no schema')
        self.tmp = tempfile.mkdtemp(prefix='pyqemu-u329-')
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def coordinator(self, **kwargs):
        coord = link.Coordinator(**kwargs)
        self.addCleanup(coord.close)
        listener = link.UnixListener(os.path.join(self.tmp, 'coord.sock'))
        coord.listen(listener)
        return coord

    def stub(self, coord, peer_id='stub', port='eth'):
        station = Station()
        mine, theirs = link.socketpair()
        coord.attach(theirs)
        peer = link.PeerLink(mine, peer_id, [link.Port(
            port, 'eth', 'inout', event=station.event)])
        peer.start()
        self.addCleanup(peer.close)
        return peer, station

    def qemu(self, netdev_extra='', chardev_extra='', **kwargs):
        path = os.path.join(self.tmp, 'coord.sock')
        q = Qemu(self.tmp, f'socket,id=c0,path={path}{chardev_extra}',
                 f'x-pyqemu-link,id=n0,chardev=c0,peer-id=q0,'
                 f'auth=none{netdev_extra}', **kwargs)
        self.addCleanup(q.close)
        return q


class OptionsTest(unittest.TestCase):
    """The D51 option surface, without a coordinator."""

    def run_qemu(self, *args):
        proc = subprocess.run([BINARY, '-M', 'none', '-nodefaults',
                               '-display', 'none', '-S', *args,
                               '-qmp', 'stdio'],
                              input=b'{"execute":"qmp_capabilities"}'
                                    b'{"execute":"quit"}',
                              capture_output=True, timeout=WAIT, check=False)
        return proc.returncode, proc.stderr.decode(errors='replace')

    def test_help(self):
        out = subprocess.run([BINARY, '-M', 'none', '-netdev', 'help'],
                             capture_output=True, check=True, timeout=WAIT)
        self.assertIn('x-pyqemu-link', out.stdout.decode().split())

    def test_errors(self):
        nd = 'x-pyqemu-link,id=n0,chardev=c0'
        cases = [
            ((f'{nd},peer-id=q0,auth=none',), 'chardev "c0" not found'),
            (('-chardev', 'null,id=c0', f'{nd},auth=none'),
             "Parameter 'peer-id' is missing"),
            (('-chardev', 'null,id=c0', f'{nd},peer-id=q0'),
             "Parameter 'auth' is missing"),
            (('-chardev', 'null,id=c0', f'{nd},peer-id=,auth=none'),
             'peer-id must be 1 to 1024 bytes'),
            (('-chardev', 'null,id=c0', f'{nd},peer-id=q,port=,auth=none'),
             'port must be 1 to 1024 bytes'),
            (('-chardev', 'null,id=c0', f'{nd},peer-id=q0,auth=token'),
             'auth=token needs token-secret'),
            (('-chardev', 'null,id=c0',
              f'{nd},peer-id=q0,auth=tls,token-secret=t'),
             'token-secret needs auth=token'),
            (('-chardev', 'null,id=c0',
              f'{nd},peer-id=q0,auth=token,token-secret=nosuch'),
             "No secret with id 'nosuch'"),
            (('-chardev', 'null,id=c0', f'{nd},peer-id=q0,auth=other'),
             "'auth' does not accept value 'other'"),
            (('-chardev', 'null,id=c0', f'{nd},peer-id=q0,auth=none',
              'x-pyqemu-link,id=n1,chardev=c0,peer-id=q1,auth=none'),
             "chardev 'c0' is already in use"),
        ]
        for args, message in cases:
            argv = []
            for arg in args:
                if arg.startswith('x-pyqemu-link'):
                    argv += ['-netdev', arg]
                else:
                    argv.append(arg)
            code, err = self.run_qemu(*argv)
            self.assertNotEqual(code, 0, (args, err))
            self.assertIn(message, err, args)
        code, err = self.run_qemu('-chardev', 'null,id=c0', '-netdev',
                                  f'{nd},peer-id=q0,auth=none,port=lan0,'
                                  f'heartbeat-ms=0')
        self.assertEqual(code, 0, err)

    def test_unstable(self):
        proc = subprocess.run(
            [BINARY, '-M', 'none', '-nodefaults', '-display', 'none', '-S',
             '-qmp', 'stdio'],
            input=b'{"execute":"qmp_capabilities"}'
                  b'{"execute":"query-qmp-schema"}{"execute":"quit"}',
            capture_output=True, timeout=WAIT, check=True)
        schema = None
        for line in proc.stdout.splitlines():
            msg = json.loads(line)
            if isinstance(msg.get('return'), list):
                schema = msg['return']
        members = [m for e in schema if e['meta-type'] == 'enum'
                   for m in e.get('members', [])
                   if m['name'] == 'x-pyqemu-link']
        self.assertEqual(len(members), 1)
        self.assertEqual(members[0].get('features'), ['unstable'])


class SessionTest(Base):
    """The netdev with the real Coordinator and a stub peer."""

    def test_session(self):
        # pylint: disable=too-many-locals,too-many-statements
        coord = self.coordinator(sync=sync.SyncPolicy('performance'),
                                 heartbeat_ms=200)
        coord.connect('q0', 'eth', 'stub', 'eth')
        peer, station = self.stub(coord)
        q = self.qemu(',heartbeat-ms=200')
        sess = coord.wait_peer('q0', WAIT)
        self.assertEqual(sess.peer_kind, 'PEER_QEMU')
        self.assertEqual(sess.caps, {'port.stream': 1})
        decl = sess.decls['eth']
        self.assertEqual((decl.kind, decl.dir),
                         ('PORT_ETH', 'DIR_INOUT'))
        self.assertEqual(list(sess.decls), ['eth'])
        info = q.wait_info(lambda i: i['state'] == 'up')
        self.assertEqual(info['sessions'], 1)
        self.assertNotEqual(info['port_id'], 0)

        # TX: guest-side frames, in order, stamped with the virtual clock
        sent = [frame(BCAST, MAC_Q, i, 60 + 300 * i) for i in range(5)]
        for data in sent:
            q.stream.send(data)
        stamps = []
        for data in sent:
            got, vtime = station.get()
            self.assertEqual(got, data)
            stamps.append(vtime)
        elapsed = time.monotonic_ns() - q.start_ns
        self.assertGreater(stamps[0], 0)
        self.assertEqual(stamps, sorted(stamps))
        self.assertLess(stamps[-1], elapsed + 1_000_000_000)
        # the largest frame QEMU's net layer carries
        big = frame(BCAST, MAC_Q, 99, NET_BUFSIZE)
        q.stream.send(big)
        self.assertEqual(station.get()[0], big)

        # RX: a frame stamped in the past is late, one in the future not
        rx = frame(MAC_Q, MAC_S, 1000)
        peer.stream_send('eth', rx, vtime_ns=1)
        self.assertEqual(q.stream.recv(), rx)
        rx2 = frame(MAC_Q, MAC_S, 1001)
        peer.stream_send('eth', rx2, vtime_ns=1 << 62)
        self.assertEqual(q.stream.recv(), rx2)
        info = q.wait_info(lambda i: i['rx'] == 2)
        self.assertEqual(info['late'], 1)
        self.assertGreater(info['max_late_ns'], 0)
        self.assertEqual(info['tx'], 6)

        # the advisory CLOCK of the heartbeat reaches the coordinator,
        # with a pace from QEMU_CLOCK_VIRTUAL; the PINGs are answered
        def clocked():
            st = coord.time_status()['peers']['q0']
            return st['events_late'] == 1 and \
                st['virtual_to_host_ratio'] is not None and st
        st = wait_for(clocked)
        self.assertTrue(st, coord.time_status())
        self.assertGreater(st['max_lateness_ns'], 0)
        self.assertEqual(st['events_dropped'], 0)
        self.assertTrue(0.5 < st['virtual_to_host_ratio'] < 2.0, st)
        self.assertTrue(wait_for(lambda: sess.stats['pong'] >= 2))
        self.assertGreater(q.info()['pong'], 0)

        # RX backpressure: the VM stopped, the net layer queues at most
        # RX_INFLIGHT_MAX frames; the rest are dropped and counted, and
        # the session stays up over several heartbeat windows
        q.qmp.cmd('stop')
        total = RX_INFLIGHT_MAX + 36
        for i in range(total):
            # stamped in the past: an applied frame is late, a dropped
            # one is never applied and never timed (D46, D53)
            peer.stream_send('eth', frame(MAC_Q, MAC_S, 2000 + i),
                             vtime_ns=1)
        info = q.wait_info(lambda i: i['rx_drop'] == 36)
        self.assertEqual(info['rx'], 2 + RX_INFLIGHT_MAX)
        self.assertEqual(info['late'], 1 + RX_INFLIGHT_MAX)
        pongs = sess.stats['pong']
        time.sleep(1.0)
        self.assertFalse(sess.is_down)
        self.assertGreater(sess.stats['pong'], pongs)
        q.stream.none_within(0.2)
        q.qmp.cmd('cont')
        for i in range(RX_INFLIGHT_MAX):
            self.assertEqual(q.stream.recv(), frame(MAC_Q, MAC_S, 2000 + i))
        q.stream.none_within(0.3)
        st = wait_for(lambda: (lambda p: p['events_dropped'] == 36 and p)(
            coord.time_status()['peers']['q0']))
        self.assertTrue(st, coord.time_status())
        self.assertEqual(st['events_late'], 1 + RX_INFLIGHT_MAX)

        # teardown: netdev_del ends the session with BYE
        q.qmp.cmd('netdev_del', id='n0')
        self.assertTrue(sess.wait_down(WAIT))
        self.assertIn('bye received: netdev deleted', sess.down_reason)
        self.assertFalse(peer.is_down)
        self.assertEqual(q.quit(), 0)

    def test_segment(self):
        coord = self.coordinator(heartbeat_ms=200)
        segment = coord.add_segment('lan')
        segment.attach('q0', 'eth')
        segment.attach('stub', 'eth')
        peer, station = self.stub(coord)
        q = self.qemu(',heartbeat-ms=200')
        coord.wait_peer('q0', WAIT)
        q.wait_info(lambda i: i['state'] == 'up')
        # a broadcast from the guest side floods to the stub and teaches
        # the segment MAC_Q; the stub's unicast reply comes back
        hello = frame(BCAST, MAC_Q, 1)
        q.stream.send(hello)
        data, vtime = station.get()
        self.assertEqual(data, hello)
        self.assertGreater(vtime, 0)
        reply = frame(MAC_Q, MAC_S, 2)
        peer.stream_send('eth', reply)
        self.assertEqual(q.stream.recv(), reply)
        ports = segment.status()['ports']
        self.assertEqual((ports[0]['peer'], ports[0]['up']), ('q0', True))
        self.assertEqual(q.quit(), 0)

    def test_advisory_under_lockstep(self):
        coord = self.coordinator(sync=sync.SyncPolicy(), heartbeat_ms=200)
        self.assertIn('time.lockstep', coord.caps)
        q = self.qemu(',heartbeat-ms=200,port=lan0')
        sess = coord.wait_peer('q0', WAIT)
        # admitted, never claimed: no time.lockstep negotiated (D55)
        self.assertEqual(sess.caps, {'port.stream': 1})
        info = q.wait_info(lambda i: i['state'] == 'up' and i['pong'] >= 2)
        self.assertEqual(info['time_drop'], 0)
        self.assertEqual(info['port_id'], 0)
        self.assertEqual(sess.decls['lan0'].kind, 'PORT_ETH')
        # an unbound port: guest-side frames are dropped and counted
        q.stream.send(frame(BCAST, MAC_Q, 1))
        q.stream.send(frame(BCAST, MAC_Q, 2))
        info = q.wait_info(lambda i: i['tx_drop'] == 2)
        self.assertEqual(info['tx'], 0)
        self.assertEqual(q.quit(), 0)

    def test_token(self):
        coord = self.coordinator(token=b'sekrit', require_token=True,
                                 heartbeat_ms=200)
        q = Qemu(self.tmp, f'socket,id=c0,path={self.tmp}/coord.sock',
                 'x-pyqemu-link,id=n0,chardev=c0,peer-id=q0,auth=token,'
                 'token-secret=tok',
                 extra=['-object', 'secret,id=tok,data=sekrit'],
                 stream=False)
        self.addCleanup(q.close)
        coord.wait_peer('q0', WAIT)
        q.wait_info(lambda i: i['state'] == 'up')
        self.assertEqual(q.quit(), 0)

    def test_refused(self):
        self.coordinator(token=b'sekrit', require_token=True)
        q = Qemu(self.tmp, f'socket,id=c0,path={self.tmp}/coord.sock',
                 'x-pyqemu-link,id=n0,chardev=c0,peer-id=q0,auth=token,'
                 'token-secret=tok',
                 extra=['-object', 'secret,id=tok,data=wrong'],
                 stream=False)
        self.addCleanup(q.close)
        info = q.wait_info(lambda i: i['state'] in ('down', 'idle'))
        self.assertIn('refused', q.qmp.hmp('info network'))
        self.assertEqual(info['sessions'], 1)
        # QEMU runs on: the netdev never came up
        self.assertEqual(q.qmp.cmd('query-status')['status'], 'running')
        self.assertEqual(q.quit(), 0)
        self.assertIn('refused: ERR_AUTH', q.output())


class RawPeer:
    """A hand-written coordinator end over the Python protobuf schema:
    every frame QEMU sends is decoded by wire.decode, every frame sent
    is built by wire.encode."""

    def __init__(self, listener):
        listener.settimeout(WAIT)
        self.sock, _ = listener.accept()
        self.sock.settimeout(WAIT)
        self.seq = 0
        self.rx = queue.Queue()
        self.reading = threading.Event()
        self.reading.set()
        self.closed = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _read(self, n):
        out = b''
        while len(out) < n:
            self.reading.wait()
            try:
                chunk = self.sock.recv(min(n - len(out), 65536))
            except socket.timeout:
                continue
            except OSError:
                return out
            if not chunk:
                return out
            out += chunk
        return out

    def _run(self):
        try:
            while True:
                got = wire.decode(pb, self._read)
                if got is None:
                    break
                self.rx.put(got)
        except Exception as exc:  # pylint: disable=broad-except
            self.rx.put(exc)
        self.closed.set()
        self.rx.put(None)

    def next(self, skip=('MSG_PING', 'MSG_CLOCK'), timeout=WAIT):
        """The next frame QEMU sent, skipping heartbeat traffic."""
        while True:
            got = self.rx.get(timeout=timeout)
            if got is None or isinstance(got, Exception):
                return got
            if wire.type_name(pb, got[0]) not in skip:
                return got

    def nothing(self, timeout=0.3):
        try:
            got = self.next(timeout=timeout)
        except queue.Empty:
            return True
        raise AssertionError(f'unexpected {got}')

    def send(self, env, payload=b'', seq=None):
        if seq is None:
            self.seq += 1
            seq = self.seq
        env.seq = seq
        self.sock.sendall(wire.encode(env, payload))

    def make(self, name, **common):
        return wire.make(pb, name, **common)

    def welcome(self, port_id=5):
        env = self.make('MSG_WELCOME')
        env.welcome.major = 1
        env.welcome.caps.add(name='port.stream', version=1)
        env.welcome.ports.add(name='eth', kind=pb.PORT_ETH, id=port_id)
        env.welcome.session_id = 'raw'
        self.send(env)

    def close(self):
        self.reading.set()
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()
        self.thread.join(WAIT)


class RawTest(Base):
    """Wire conformance against a raw peer."""

    def raw_qemu(self, hb=0):
        path = os.path.join(self.tmp, 'raw.sock')
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(path)
        listener.listen(4)
        self.addCleanup(listener.close)
        q = Qemu(self.tmp, f'socket,id=c0,path={path},reconnect-ms=100',
                 f'x-pyqemu-link,id=n0,chardev=c0,peer-id=q0,auth=none,'
                 f'heartbeat-ms={hb}')
        self.addCleanup(q.close)
        return q, listener

    def accept(self, listener):
        raw = RawPeer(listener)
        self.addCleanup(raw.close)
        hello, payload = raw.next()
        self.assertEqual(payload, b'')
        self.assertEqual((hello.type, hello.seq), (pb.MSG_HELLO, 1))
        self.assertEqual(hello.WhichOneof('body'), 'hello')
        h = hello.hello
        self.assertEqual((h.major, h.minor, h.peer_kind, h.peer_id),
                         (1, 0, pb.PEER_QEMU, 'q0'))
        self.assertEqual((h.auth.scheme, h.auth.credential), ('none', b''))
        self.assertEqual([(c.name, c.version) for c in h.caps],
                         [('port.stream', 1)])
        ports, _ = raw.next()
        self.assertEqual((ports.type, ports.seq), (pb.MSG_PORTS, 2))
        self.assertEqual([(d.name, d.kind, d.dir, d.width)
                          for d in ports.ports.decls],
                         [('eth', pb.PORT_ETH, pb.DIR_INOUT, 0)])
        return raw

    def ping(self, raw, corr):
        env = raw.make('MSG_PING', corr_id=corr)
        env.ping.nonce = corr + 1000
        raw.send(env)
        rsp, _ = raw.next()
        self.assertEqual((rsp.type, rsp.corr_id, rsp.pong.nonce),
                         (pb.MSG_PONG, corr, corr + 1000))
        self.assertEqual(rsp.WhichOneof('body'), 'pong')

    def expect_error(self, raw, corr, code):
        rsp, _ = raw.next()
        self.assertEqual((rsp.type, rsp.corr_id, rsp.error.code),
                         (pb.MSG_ERROR, corr, code), rsp)

    def test_conformance(self):
        # pylint: disable=too-many-statements
        q, listener = self.raw_qemu()
        raw = self.accept(listener)
        # PING is answered before WELCOME too
        self.ping(raw, 1)
        raw.welcome()
        q.wait_info(lambda i: i['state'] == 'up' and i['port_id'] == 5)

        # unserved requests get an ERROR, events never do
        req = raw.make('MSG_MMIO_READ_REQ', corr_id=77, port=5)
        req.mmio_read_req.addr = 0
        req.mmio_read_req.size = 4
        raw.send(req)
        self.expect_error(raw, 77, pb.ERR_UNSUPPORTED)
        req.corr_id = 78
        req.port = 9
        raw.send(req)
        self.expect_error(raw, 78, pb.ERR_UNKNOWN_PORT)
        unknown = pb.Envelope(type=99, corr_id=79)
        raw.send(unknown)
        self.expect_error(raw, 79, pb.ERR_UNSUPPORTED)
        bad = raw.make('MSG_MMIO_READ_REQ', corr_id=80, port=5)
        bad.mmio_read_req.size = 3
        raw.send(bad)
        self.expect_error(raw, 80, pb.ERR_MALFORMED)
        raw.send(pb.Envelope(type=99))
        gpio = raw.make('MSG_GPIO_LEVEL', port=5)
        gpio.gpio_level.level = True
        raw.send(gpio)
        raw.send(raw.make('MSG_CLAIM'))
        raw.send(raw.make('MSG_STREAM_DATA', port=5))        # no payload
        raw.send(raw.make('MSG_STREAM_DATA', port=6), b'x' * 60)
        # oversize, stamped in the past: dropped, never timed late
        raw.send(raw.make('MSG_STREAM_DATA', port=5, vtime_ns=1),
                 b'x' * 100000)
        raw.send(raw.make('MSG_RESET'))
        raw.send(raw.make('MSG_PONG', corr_id=1234))
        raw.send(raw.make('MSG_ERROR', corr_id=4321))
        self.ping(raw, 2)       # the first answer after the events
        info = q.info()
        # the PONG without a PING is a heartbeat's (peer.py counts it)
        self.assertEqual((info['rx_drop'], info['time_drop'], info['err_tx'],
                          info['pong'], info['unmatched'], info['rx'],
                          info['late'], info['max_late_ns']),
                         (6, 1, 4, 1, 1, 0, 0, 0))

        # a duplicate seq is discarded; a stream frame is delivered
        dup = raw.make('MSG_STREAM_DATA', port=5)
        raw.send(dup, frame(BCAST, MAC_S, 1), seq=raw.seq)
        data = frame(MAC_Q, MAC_S, 2)
        raw.send(raw.make('MSG_STREAM_DATA', port=5, vtime_ns=5), data)
        self.assertEqual(q.stream.recv(), data)
        info = q.wait_info(lambda i: i['rx'] == 1)
        self.assertEqual((info['dup'], info['late']), (1, 1))

        # a past-stamped frame over NET_BUFSIZE is dropped before it is
        # applied: rx_drop (events_dropped) counts it, the lateness
        # counters do not move (D46, D53: timed at application only)
        before = q.info()
        self.assertGreater(before['max_late_ns'], 0)
        raw.send(raw.make('MSG_STREAM_DATA', port=5, vtime_ns=1),
                 b'y' * (NET_BUFSIZE + 1))
        self.ping(raw, 4)
        after = q.info()
        self.assertEqual(after['rx_drop'], before['rx_drop'] + 1)
        self.assertEqual((after['rx'], after['late'], after['max_late_ns']),
                         (before['rx'], before['late'],
                          before['max_late_ns']))

        # TX: one STREAM_DATA per guest frame on the bound port
        tx = frame(BCAST, MAC_Q, 3)
        q.stream.send(tx)
        env, payload = raw.next()
        self.assertEqual((env.type, env.port, payload),
                         (pb.MSG_STREAM_DATA, 5, tx))
        self.assertEqual(env.WhichOneof('body'), 'stream')
        self.assertGreater(env.vtime_ns, 0)
        last_seq = env.seq

        # TX backpressure: this peer stops reading; frames past the
        # bounded send buffer are dropped, QEMU stays responsive, and
        # what was queued arrives later with contiguous seq numbers
        raw.reading.clear()
        count = 48
        for i in range(count):
            q.stream.send(frame(BCAST, MAC_Q, 100 + i, 60000))
        info = q.wait_info(lambda i: i['tx'] + i['tx_drop'] == count + 1)
        self.assertGreater(info['tx_drop'], 0)
        start = time.monotonic()
        self.assertEqual(q.qmp.cmd('query-status')['status'], 'running')
        self.assertLess(time.monotonic() - start, 1.0)
        raw.reading.set()
        seqs = []
        for _ in range(info['tx'] - 1):
            env, payload = raw.next()
            self.assertEqual(env.type, pb.MSG_STREAM_DATA)
            self.assertEqual(len(payload), 60000)
            seqs.append(env.seq)
        self.assertEqual(seqs, list(range(last_seq + 1,
                                          last_seq + 1 + len(seqs))))
        self.ping(raw, 3)

        # BYE ends the session; the reconnecting chardev starts a new
        # one from seq 1 (the old one is not replayed)
        bye = raw.make('MSG_BYE')
        bye.bye.reason = 'done'
        raw.send(bye)
        self.assertIsNone(raw.next())
        raw = self.accept(listener)
        q.wait_info(lambda i: i['sessions'] == 2)
        # a BYE is not a fault: nothing is logged for it
        self.assertNotIn('bye received', q.output())

        # a framing fault closes the transport
        raw.welcome()
        q.wait_info(lambda i: i['state'] == 'up')
        raw.sock.sendall(struct.pack('<I', wire.MAX_FRAME + 1))
        self.assertIsNone(raw.next())
        self.assertIn('framing fault: frame_len', q.output())

        # an Envelope that does not decode
        raw = self.accept(listener)
        raw.welcome()
        q.wait_info(lambda i: i['state'] == 'up' and i['sessions'] == 3)
        header = b'\x08\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\x01'
        raw.sock.sendall(struct.pack('<IH', 2 + len(header), len(header)) +
                         header)
        self.assertIsNone(raw.next())
        self.assertIn('header does not decode', q.output())

        # a seq gap
        raw = self.accept(listener)
        raw.welcome()
        q.wait_info(lambda i: i['state'] == 'up' and i['sessions'] == 4)
        raw.send(raw.make('MSG_RESET'), seq=raw.seq + 2)
        self.assertIsNone(raw.next())
        self.assertIn('seq gap: 3 after 1', q.output())

        # a WELCOME that binds a port this side did not declare
        raw = self.accept(listener)
        env = raw.make('MSG_WELCOME')
        env.welcome.major = 1
        env.welcome.ports.add(name='other', kind=pb.PORT_ETH, id=1)
        raw.send(env)
        self.assertIsNone(raw.next())
        self.assertIn('WELCOME binding other/1 is invalid', q.output())
        self.assertEqual(q.quit(), 0)

    def test_heartbeat(self):
        q, listener = self.raw_qemu(hb=100)
        raw = self.accept(listener)
        raw.welcome()
        q.wait_info(lambda i: i['state'] == 'up')
        # PING with the advisory CLOCK in one write, every heartbeat
        ping, _ = raw.next(skip=())
        clock, _ = raw.next(skip=())
        self.assertEqual((ping.type, clock.type), (pb.MSG_PING, pb.MSG_CLOCK))
        self.assertEqual(ping.ping.nonce, ping.corr_id)
        self.assertEqual(clock.seq, ping.seq + 1)
        self.assertEqual(clock.vtime_ns, ping.vtime_ns)
        # silence: the session goes down after 3 x 100 ms
        start = time.monotonic()
        self.assertIsNone(raw.next())
        self.assertLess(time.monotonic() - start, 5.0)
        self.assertIn('heartbeat: no frame received', q.output())
        raw = self.accept(listener)
        self.assertEqual(q.quit(), 0)

    def test_handshake_timeout(self):
        _, listener = self.raw_qemu()
        raw = self.accept(listener)
        start = time.monotonic()
        self.assertIsNone(raw.next(timeout=10))
        self.assertGreater(time.monotonic() - start, 4.0)


def main():
    global BINARY  # pylint: disable=global-statement
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binary', required=True)
    parser.add_argument('--gendir', help='protoc --python_out directory')
    args, rest = parser.parse_known_args()
    if not hasattr(socket, 'AF_UNIX'):
        print('SKIP: no Unix sockets', file=sys.stderr)
        sys.exit(SKIP)
    BINARY = args.binary
    reason = setup(args.gendir)
    if reason:
        print(f'SKIP: {reason}', file=sys.stderr)
        sys.exit(SKIP)
    unittest.main(argv=[sys.argv[0]] + rest, verbosity=2)


if __name__ == '__main__':
    main()
