#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# The can-host-pyqemu-link object (pyqemu U426, D77 O2 stage B) of a
# stock qemu-system-arm built with --enable-pyqemu-link, as a peer of
# the pyqemu link coordinator in this process.
#
# No guest and no CAN controller: the machine is "none" and stays
# stopped (-S), and two can-host-pyqemu-link objects l0 and l1 share one
# can-bus, so a frame a stub peer sends to l0 crosses the QEMU CAN bus
# (can_bus_client_send) and leaves through l1 to a second stub peer:
# both directions of the C frame path in one process.
#
# - options: the property checks, the chardev lookup, the late object
#   creation after -chardev;
# - a session per object with the real Coordinator: the handshake
#   (PEER_QEMU, only port.stream, an inout PORT_CAN port), classical,
#   FD, RTR and extended frames byte for byte in both directions through
#   two CanSegments, while the VM is paused (D77 O9);
# - D77 O3 rules in C: malformed payloads (size, length, flags) dropped
#   and counted, the session stays up;
# - the migration blocker (D77 O6), object-del with BYE, teardown;
# - TX backpressure toward a raw coordinator that does not read: the
#   bounded send queue drops and counts, QEMU stays responsive, and the
#   frames that were queued arrive with contiguous seq once it reads.
#
# Needs the protobuf runtime and the generated schema module (meson
# passes --gendir) and exits 77 (skip) without them, like pyqemu-link.
#
# Usage: test_can_link_qemu.py --binary <qemu-system-arm>
#                              [--gendir <build>] [unittest args]

"""The can-host-pyqemu-link object (pyqemu U426)."""

import argparse
import os
import queue
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest

sys.dont_write_bytecode = True
SRCDIR = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.realpath(__file__))))
sys.path[:0] = [SRCDIR, os.path.join(SRCDIR, 'python')]

SKIP = 77
WAIT = 10.0

# pylint: disable=invalid-name,missing-function-docstring
# pylint: disable=protected-access
link = can = nd = None
BINARY = None

GOLDEN_STD = bytes([0x23, 0x01, 0, 0, 3, 0, 0, 0, 0x11, 0x22, 0x33]) + \
    bytes(61)
GOLDEN_FD = bytes([0xf0, 0xde, 0xbc, 0x9a, 12, 0x11, 0, 0]) + \
    bytes(range(12)) + bytes(52)
GOLDEN_RTR = bytes([0xff, 0x07, 0x00, 0x40]) + bytes(68)


def setup(gendir):
    """Import pyqemu.link and the netdev test's helpers; return a skip
    reason."""
    # pylint: disable=import-outside-toplevel,global-statement
    global link, can, nd
    import test_link_netdev as netdev_test
    reason = netdev_test.setup(gendir)
    if reason:
        return reason
    from pyqemu.link import can as can_mod
    link, can, nd = netdev_test.link, can_mod, netdev_test
    return None


def wait_for(predicate, timeout=WAIT, step=0.01):
    end = time.monotonic() + timeout
    while True:
        value = predicate()
        if value or time.monotonic() > end:
            return value
        time.sleep(step)


class Qemu:
    """qemu-system-arm -M none -S with can-bus cb0 and the given
    can-host-pyqemu-link objects (each a dict of properties, plus
    'path' for its socket chardev)."""

    def __init__(self, tmp, hosts, extra=()):
        self.tmp = tmp
        qmp_path = os.path.join(tmp, 'qmp.sock')
        qmp_listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        qmp_listener.bind(qmp_path)
        qmp_listener.listen(1)
        qmp_listener.settimeout(0.05)
        args = [BINARY, '-M', 'none', '-nodefaults', '-display', 'none',
                '-S', '-chardev',
                f'socket,id=qmp,path={qmp_path},server=off',
                '-mon', 'chardev=qmp,mode=control',
                '-object', 'can-bus,id=cb0']
        for i, host in enumerate(hosts):
            host = dict(host)
            path = host.pop('path')
            chardev = f'socket,id=c{i},path={path}'
            if 'reconnect' in host:
                chardev += f',reconnect-ms={host.pop("reconnect")}'
            args += ['-chardev', chardev]
            props = ','.join(f'{k}={v}' for k, v in host.items())
            args += ['-object', f'can-host-pyqemu-link,id=l{i},canbus=cb0,'
                     f'chardev=c{i},{props}']
        args += list(extra)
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
            self.qmp = nd.Qmp(conn)
        except BaseException:
            self.proc.kill()
            self.proc.wait()
            raise
        finally:
            qmp_listener.close()

    def output(self):
        if not self.log.closed:
            self.log.flush()
        with open(self.log_path, 'rb') as f:
            return f.read().decode(errors='replace')

    def status(self, name='l0'):
        text = self.qmp.cmd('qom-get', path=f'/objects/{name}',
                            property='status')
        out = {}
        for item in text.split(' '):
            key, _, value = item.partition('=')
            out[key] = int(value) if value.isdigit() else value
        return out

    def wait_status(self, predicate, name='l0', timeout=WAIT):
        last = {}

        def check():
            last.clear()
            last.update(self.status(name))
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
        """Quit (so LeakSanitizer runs), else kill; idempotent."""
        qmp = getattr(self, 'qmp', None)
        if self.proc.poll() is None and qmp is not None:
            try:
                qmp.cmd('quit')
                self.proc.wait(WAIT)
            except (EOFError, OSError, RuntimeError,
                    subprocess.TimeoutExpired):
                pass
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()
        if qmp is not None:
            qmp.close()
        if not self.log.closed:
            self.log.close()

    def sanitizer_reports(self):
        """ASan/LSan/UBSan reports in the log."""
        return [line for line in self.output().splitlines()
                if 'ERROR: AddressSanitizer' in line or
                'ERROR: LeakSanitizer' in line or 'runtime error:' in line]


class Station:
    """A stub peer's can port: records (payload, vtime_ns)."""

    def __init__(self):
        self.got = queue.Queue()

    def event(self, data, vtime_ns):
        self.got.put((bytes(data), vtime_ns))

    def get(self, timeout=WAIT):
        return self.got.get(timeout=timeout)

    def none_within(self, timeout):
        try:
            got = self.got.get(timeout=timeout)
        except queue.Empty:
            return True
        raise AssertionError(f'unexpected frame {got[0][:8].hex()}')


class Base(unittest.TestCase):
    """A temporary directory; skipped without the schema."""

    def setUp(self):
        if link is None:
            self.skipTest('no schema')
        self.tmp = tempfile.mkdtemp(prefix='pyqemu-u426-')
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.path = os.path.join(self.tmp, 'coord.sock')

    def coordinator(self, **kwargs):
        coord = link.Coordinator(**kwargs)
        self.addCleanup(coord.close)
        coord.listen(link.UnixListener(self.path))
        return coord

    def stub(self, coord, peer_id):
        station = Station()
        mine, theirs = link.socketpair()
        coord.attach(theirs)
        peer = link.PeerLink(mine, peer_id, [link.Port(
            'can0', 'can', 'inout', event=station.event)])
        peer.start()
        self.addCleanup(peer.close)
        return peer, station

    def qemu(self, hosts, **kwargs):
        q = Qemu(self.tmp, hosts, **kwargs)
        # cleanups run last-in first-out: close, then the check
        self.addCleanup(lambda: self.assertEqual(q.sanitizer_reports(), []))
        self.addCleanup(q.close)
        return q


class OptionsTest(unittest.TestCase):
    """The property surface, without a coordinator."""

    def run_qemu(self, *args):
        proc = subprocess.run([BINARY, '-M', 'none', '-nodefaults',
                               '-display', 'none', '-S',
                               '-object', 'can-bus,id=cb0', *args,
                               '-qmp', 'stdio'],
                              input=b'{"execute":"qmp_capabilities"}'
                                    b'{"execute":"quit"}',
                              capture_output=True, timeout=WAIT, check=False)
        return proc.returncode, proc.stderr.decode(errors='replace')

    def test_errors(self):
        obj = 'can-host-pyqemu-link,id=l0,canbus=cb0'
        cases = [
            (f'{obj},chardev=c0,auth=none', "Parameter 'peer-id' is missing"),
            (f'{obj},chardev=c0,peer-id=q', "Parameter 'auth' is missing"),
            (f'{obj},peer-id=q,auth=none', "Parameter 'chardev' is missing"),
            (f'{obj},chardev=c0,peer-id=q,auth=other',
             'auth must be none, tls or token'),
            (f'{obj},chardev=nope,peer-id=q,auth=none',
             'chardev "nope" not found'),
            (f'{obj},chardev=c0,peer-id=q,auth=token',
             'auth=token needs token-secret'),
            (f'{obj},chardev=c0,peer-id=q,auth=none,token-secret=t',
             'token-secret needs auth=token'),
            (f'{obj},chardev=c0,peer-id=q,auth=token,token-secret=nosuch',
             "No secret with id 'nosuch'"),
            (f'{obj},chardev=c0,peer-id=,auth=none',
             'peer-id must be 1 to 1024 bytes'),
            (f'{obj},chardev=c0,peer-id=q,port=,auth=none',
             'port must be 1 to 1024 bytes'),
            ('can-host-pyqemu-link,id=l0,canbus=nobus,chardev=c0,'
             'peer-id=q,auth=none', "nobus"),
        ]
        for spec, message in cases:
            code, err = self.run_qemu('-chardev', 'null,id=c0',
                                      '-object', spec)
            self.assertNotEqual(code, 0, (spec, err))
            self.assertIn(message, err, spec)
        # two objects on one chardev
        code, err = self.run_qemu(
            '-chardev', 'null,id=c0',
            '-object', f'{obj},chardev=c0,peer-id=q,auth=none',
            '-object', 'can-host-pyqemu-link,id=l1,canbus=cb0,chardev=c0,'
            'peer-id=r,auth=none')
        self.assertNotEqual(code, 0)
        self.assertIn("chardev 'c0' is already in use", err)
        # the migration blocker refused up front (D77 O6)
        code, err = self.run_qemu(
            '--only-migratable', '-chardev', 'null,id=c0',
            '-object', f'{obj},chardev=c0,peer-id=q,auth=none')
        self.assertNotEqual(code, 0)
        self.assertIn('a pyqemu link session cannot be migrated', err)
        # the object comes after -chardev on the command line or not
        code, err = self.run_qemu(
            '-object', f'{obj},chardev=c0,peer-id=q,auth=none,port=can1,'
            'heartbeat-ms=0', '-chardev', 'null,id=c0')
        self.assertEqual(code, 0, err)

    def test_help(self):
        out = subprocess.run([BINARY, '-object', 'help'],
                             capture_output=True, check=True, timeout=WAIT)
        self.assertIn('can-host-pyqemu-link', out.stdout.decode())
        out = subprocess.run([BINARY, '-object',
                              'can-host-pyqemu-link,help'],
                             capture_output=True, check=True, timeout=WAIT)
        text = out.stdout.decode()
        for prop in ('canbus', 'chardev', 'peer-id', 'port', 'auth',
                     'token-secret', 'heartbeat-ms'):
            self.assertIn(prop, text)
        # "status" is read-only: not an option


class SessionTest(Base):
    """Two link objects on one QEMU CAN bus, two stub peers."""

    def compose(self, **kwargs):
        coord = self.coordinator(**kwargs)
        lan0 = coord.add_can_segment('bus0')
        lan1 = coord.add_can_segment('bus1')
        lan0.attach('q0', 'can')
        lan0.attach('sa', 'can0')
        lan1.attach('q1', 'can')
        lan1.attach('sb', 'can0')
        sa, st_a = self.stub(coord, 'sa')
        sb, st_b = self.stub(coord, 'sb')
        q = self.qemu([{'path': self.path, 'peer-id': 'q0', 'auth': 'none'},
                       {'path': self.path, 'peer-id': 'q1', 'auth': 'none',
                        'heartbeat-ms': 200}])
        q.wait_status(lambda s: s['state'] == 'up', 'l0')
        q.wait_status(lambda s: s['state'] == 'up', 'l1')
        return coord, q, (sa, st_a), (sb, st_b), (lan0, lan1)

    def test_frames(self):
        coord, q, (sa, st_a), (sb, st_b), (lan0, _) = self.compose()
        sess = coord.session('q0')
        self.assertEqual(sess.peer_kind, 'PEER_QEMU')
        self.assertEqual(sess.caps, {'port.stream': 1})
        decl = sess.decls['can']
        self.assertEqual((decl.kind, decl.dir), ('PORT_CAN', 'DIR_INOUT'))
        ext = can.encode(can.CanFrame(0x12345678 | can.EFF_FLAG,
                                      b'\x01' * 8))
        esi = can.encode(can.CanFrame(0x55, bytes(range(64)),
                                      can.FLAG_TYPE_FD | can.FLAG_ESI))
        frames = [GOLDEN_STD, GOLDEN_FD, GOLDEN_RTR, ext, esi]
        # the VM is paused (-S): frames are delivered all the same (O9)
        self.assertEqual(q.qmp.cmd('query-status')['status'], 'prelaunch')
        for payload in frames:
            sa.stream_send('can0', payload)
        got = [st_b.get() for _ in frames]
        self.assertEqual([d for d, _ in got], frames)
        # stamped by QEMU (QEMU_CLOCK_VIRTUAL, 0 while never run)
        self.assertEqual({v for _, v in got}, {0})
        # and back: sb -> l1 -> bus -> l0 -> sa, never back to sb
        for payload in reversed(frames):
            sb.stream_send('can0', payload)
        self.assertEqual([st_a.get()[0] for _ in frames],
                         list(reversed(frames)))
        st_a.none_within(0.2)
        st_b.none_within(0.0)
        # O3: a lenient RTR with a length crosses QEMU and leaves l1
        # normalised to length 0 (the C encoder)
        lenient = bytearray(GOLDEN_RTR)
        lenient[4] = 2
        lenient[8:10] = b'\xaa\xbb'
        sa.stream_send('can0', bytes(lenient))
        self.assertEqual(st_b.get()[0], GOLDEN_RTR)
        s0 = q.status('l0')
        self.assertEqual((s0['rx'], s0['tx'], s0['tx_drop'],
                          s0['rx_drop']), (6, 5, 0, 0))
        self.assertEqual(lan0.status()['ports'][0]['tx'], 6)
        # run the VM: virtual time moves and stamps follow it
        q.qmp.cmd('cont')
        time.sleep(0.05)
        sa.stream_send('can0', GOLDEN_STD)
        self.assertGreater(st_b.get()[1], 0)
        # the heartbeat of l1 runs (200 ms)
        q.wait_status(lambda s: s['pong'] >= 1, 'l1')
        self.assertEqual(q.quit(), 0)
        self.assertTrue(wait_for(lambda: coord.session('q0') is None))

    def test_malformed(self):
        # a point-to-point link to q0: the coordinator relays any
        # STREAM_DATA, so the O3 checks of the C object are what refuse
        coord = self.coordinator()
        coord.connect('sa', 'can0', 'q0', 'can')
        lan1 = coord.add_can_segment('bus1')
        lan1.attach('q1', 'can')
        lan1.attach('sb', 'can0')
        sa, _ = self.stub(coord, 'sa')
        _, st_b = self.stub(coord, 'sb')
        q = self.qemu([{'path': self.path, 'peer-id': 'q0', 'auth': 'none'},
                       {'path': self.path, 'peer-id': 'q1', 'auth': 'none'}])
        q.wait_status(lambda s: s['state'] == 'up', 'l0')
        q.wait_status(lambda s: s['state'] == 'up', 'l1')
        bad = [bytes(1), bytes(16), bytes(71), bytes(73), bytes(2060),
               bytes([0, 0, 0, 0, 9]) + bytes(67),
               bytes([0, 0, 0, 0, 65, 0x10]) + bytes(66),
               bytes([0, 0, 0, 0, 0, 0x20]) + bytes(66),
               bytes([0, 0, 0, 0, 0, 0x80]) + bytes(66)]
        for payload in bad:
            sa.stream_send('can0', payload)
        sa.stream_send('can0', GOLDEN_FD)
        self.assertEqual(st_b.get()[0], GOLDEN_FD)
        s0 = q.wait_status(lambda s: s['malformed'] == len(bad))
        self.assertEqual((s0['rx'], s0['rx_drop'], s0['state'],
                          s0['err_tx']), (1, len(bad), 'up', 0))
        st_b.none_within(0.1)
        self.assertFalse(coord.session('q0').is_down)

    def test_migration_blocked(self):
        _, q, _, _, _ = self.compose()
        with self.assertRaises(RuntimeError) as cm:
            q.qmp.cmd('migrate', uri='exec:cat>/dev/null')
        self.assertRegex(str(cm.exception),
                         r"can-host-pyqemu-link 'l[01]': a pyqemu link "
                         r"session cannot be migrated")

    def test_object_del(self):
        coord, q, (sa, _), (_, st_b), _ = self.compose()
        downs = []
        coord.on_down = lambda peer, reason: downs.append((peer, reason))
        q.qmp.cmd('object-del', id='l1')
        self.assertTrue(wait_for(lambda: coord.session('q1') is None))
        self.assertTrue(wait_for(lambda: downs))
        self.assertIn('can-host-pyqemu-link deleted', downs[0][1])
        # the bus lives on: l0 still up, frames now reach nobody
        sa.stream_send('can0', GOLDEN_STD)
        q.wait_status(lambda s: s['rx'] == 1)
        st_b.none_within(0.2)
        # with l1 gone the blocker of l0 remains, then none at all
        q.qmp.cmd('object-del', id='l0')
        self.assertTrue(wait_for(lambda: coord.session('q0') is None))
        # both blockers went with their objects (D77 O6)
        q.qmp.cmd('migrate', uri='exec:cat>/dev/null')
        self.assertTrue(wait_for(
            lambda: q.qmp.cmd('query-migrate').get('status') in
            ('completed', 'failed'), timeout=WAIT, step=0.05))
        self.assertEqual(q.qmp.cmd('query-migrate')['status'], 'completed')
        self.assertEqual(q.quit(), 0)


class TokenTest(Base):
    """auth=token through a secret object, and a refusal."""

    def test_token(self):
        coord = self.coordinator(token=b's3cr3t', require_token=True)
        lan = coord.add_can_segment('bus')
        lan.attach('q0', 'can')
        q = self.qemu([{'path': self.path, 'peer-id': 'q0',
                        'auth': 'token', 'token-secret': 'tok'}],
                      extra=('-object', 'secret,id=tok,data=s3cr3t'))
        q.wait_status(lambda s: s['state'] == 'up')
        self.assertEqual(coord.session('q0').peer_kind, 'PEER_QEMU')

    def test_refused(self):
        self.coordinator(token=b's3cr3t', require_token=True)
        q = self.qemu([{'path': self.path, 'peer-id': 'q0',
                        'auth': 'token', 'token-secret': 'tok'}],
                      extra=('-object', 'secret,id=tok,data=wrong'))
        st = q.wait_status(lambda s: s['state'] in ('down', 'idle') and
                           s['sessions'] >= 1)
        self.assertIn('ERR_AUTH', q.qmp.cmd('qom-get', path='/objects/l0',
                                            property='status'))
        del st


class RuntimeTest(Base):
    """object-add at run time, and a system reset that keeps the
    session."""

    def test_object_add_reset(self):
        coord = self.coordinator()
        lan = coord.add_can_segment('bus')
        lan.attach('q0', 'can')
        lan.attach('q9', 'can')
        q = self.qemu([{'path': self.path, 'peer-id': 'q0',
                        'auth': 'none'}])
        q.wait_status(lambda s: s['state'] == 'up')
        q.qmp.cmd('chardev-add', id='c9', backend={
            'type': 'socket', 'data': {
                'addr': {'type': 'unix', 'data': {'path': self.path}},
                'server': False}})
        q.qmp.cmd('object-add', **{'qom-type': 'can-host-pyqemu-link',
                                   'id': 'l9', 'canbus': 'cb0',
                                   'chardev': 'c9', 'peer-id': 'q9',
                                   'auth': 'none'})
        q.wait_status(lambda s: s['state'] == 'up' and s['port_id'] == 1,
                      'l9')
        # properties are fixed once connected
        with self.assertRaises(RuntimeError):
            q.qmp.cmd('qom-set', path='/objects/l9', property='port',
                      value='x')
        q.qmp.cmd('system_reset')
        q.qmp.cmd('cont')
        time.sleep(0.2)
        for name in ('l0', 'l9'):
            st = q.status(name)
            self.assertEqual((st['state'], st['sessions']), ('up', 1))
        q.qmp.cmd('object-del', id='l9')
        self.assertTrue(wait_for(lambda: coord.session('q9') is None))
        q.qmp.cmd('chardev-remove', id='c9')
        self.assertEqual(q.quit(), 0)


class RawCoordinator:
    """A hand-written coordinator end for one object: HELLO/PORTS in,
    WELCOME out, then optionally stops reading."""

    def __init__(self, listener):
        self.raw = nd.RawPeer(listener)
        self.pb = nd.pb

    def handshake(self, port_id=9):
        hello, _ = self.raw.next()
        assert hello.type == self.pb.MSG_HELLO, hello
        ports, _ = self.raw.next()
        assert [(d.name, d.kind, d.dir) for d in ports.ports.decls] == \
            [('can', self.pb.PORT_CAN, self.pb.DIR_INOUT)], ports
        env = self.raw.make('MSG_WELCOME')
        env.welcome.major = 1
        env.welcome.caps.add(name='port.stream', version=1)
        env.welcome.ports.add(name='can', kind=self.pb.PORT_CAN, id=port_id)
        env.welcome.session_id = 'raw'
        self.raw.send(env)

    def close(self):
        self.raw.close()


class BackpressureTest(Base):
    """l1's send queue toward a coordinator that does not read."""

    def test_tx_queue(self):
        coord = self.coordinator()
        lan0 = coord.add_can_segment('bus0')
        lan0.attach('q0', 'can')
        lan0.attach('sa', 'can0')
        sa, _ = self.stub(coord, 'sa')
        raw_path = os.path.join(self.tmp, 'raw.sock')
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(raw_path)
        listener.listen(1)
        self.addCleanup(listener.close)
        q = self.qemu([{'path': self.path, 'peer-id': 'q0', 'auth': 'none',
                        'heartbeat-ms': 0},
                       {'path': raw_path, 'peer-id': 'q1', 'auth': 'none',
                        'heartbeat-ms': 0}])
        raw = RawCoordinator(listener)
        self.addCleanup(raw.close)
        raw.handshake()
        q.wait_status(lambda s: s['state'] == 'up', 'l1')
        q.wait_status(lambda s: s['state'] == 'up', 'l0')
        raw.raw.reading.clear()
        # a 2 MiB-ish burst against a 256 KiB queue plus the socket
        n = 20000
        for i in range(n):
            sa.stream_send('can0', can.encode(can.CanFrame(i & 0x7ff,
                                                           bytes(8))))
        s1 = q.wait_status(lambda s: s['tx'] + s['tx_drop'] == n, 'l1',
                           timeout=60)
        self.assertGreater(s1['tx_drop'], 0)
        self.assertEqual(s1['state'], 'up')
        # QEMU stays responsive while the peer does not read
        self.assertEqual(q.qmp.cmd('query-status')['status'], 'prelaunch')
        raw.raw.reading.set()
        seqs = []
        for _ in range(s1['tx']):
            env, payload = raw.raw.next()
            self.assertEqual(env.type, nd.pb.MSG_STREAM_DATA)
            self.assertEqual((env.port, len(payload)), (9, 72))
            seqs.append(env.seq)
        self.assertEqual(seqs, list(range(3, 3 + s1['tx'])))
        self.assertEqual(q.status('l1')['queued'], 0)


def main():
    global BINARY  # pylint: disable=global-statement
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binary', required=True)
    parser.add_argument('--gendir')
    args, rest = parser.parse_known_args()
    BINARY = args.binary
    if not hasattr(socket, 'AF_UNIX'):
        print('SKIP: no Unix sockets', file=sys.stderr)
        sys.exit(SKIP)
    reason = setup(args.gendir)
    if reason:
        print(f'SKIP: {reason}', file=sys.stderr)
        sys.exit(SKIP)
    nd.BINARY = BINARY
    unittest.main(argv=[sys.argv[0]] + rest, verbosity=2)


if __name__ == '__main__':
    main()
