#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# Link fault injection (pyqemu U40, D6 R2, section 12 of
# .agents/knowledge/patterns/interconnect-protocol.md).
#
# pyqemu.link.faults.FaultTransport wraps a transport of the U37 stub
# peers of test_link.py ("cpu" initiator, "dev" target, both through a
# Coordinator) and drops, duplicates, reorders, delays or tampers with
# whole frames, or disconnects.  Each case checks the section 10 rule it
# exercises and records what was observed; the table printed to stderr
# at the end (and kept in the meson test log) gives pass/fail per fault
# case.  Further cases: authentication failures (a tampered token, peer
# id, scheme or major, "none" on a shared transport), unknown fields,
# capabilities and message types, and one fault scenario over every
# transport (loopback, socketpair, Unix socket, TCP/mutual TLS).  No
# QEMU is involved.
#
# Prerequisites and the exit code 77 are those of test_link.py; the TLS
# cases also need the openssl command (as test_link_net.py) and are
# skipped without it.
#
# Usage: test_link_fault.py [--gendir <build>] [--protoc <protoc>]
#                           [unittest args]

"""Link fault injection (pyqemu U40)."""

import argparse
import os
import shutil
import struct
import sys
import tempfile
import threading
import time
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))

# pylint: disable=wrong-import-position
import test_link as base    # noqa: E402
from test_link import (WAIT, Cpu, Dev, capture, compose,  # noqa: E402
                       link_threads, wait_for)

# pylint: disable=invalid-name,missing-function-docstring
# pylint: disable=protected-access

faults = None       # pyqemu.link.faults, imported once the runtime is known
# test id -> (fault case, observed behaviour)
OBSERVED = {}
# An unknown Envelope field (number 100, varint 1): proto3 must ignore it.
UNKNOWN_FIELD = b'\xa0\x06\x01'


def observe(test, case, text):
    OBSERVED[test.id()] = (case, text)


class CountingDev(Dev):
    """The target stub, counting the accesses it served."""

    def __init__(self):
        super().__init__()
        self.served = 0

    def read(self, addr, size):
        self.served += 1
        return super().read(addr, size)

    def write(self, addr, size, value):
        self.served += 1
        super().write(addr, size, value)


class _FaultBase(unittest.TestCase):
    """A coordinator and helpers to attach peers through faults."""

    heartbeat_ms = 0        # the coordinator's; per peer in `peer`

    def setUp(self):
        self.downs = []
        self.coord = base.link.Coordinator(
            heartbeat_ms=self.heartbeat_ms, default_deadline_ms=2000,
            on_down=lambda peer, reason: self.downs.append((peer, reason)),
            token=b'secret')
        compose(self.coord)
        self.links = []
        self.dev_stub = CountingDev()
        self.cpu_stub = Cpu()

    def tearDown(self):
        self.coord.close()
        for peer in self.links:
            peer.close()
        self.assertTrue(wait_for(lambda: not link_threads()),
                        f'threads left: {link_threads()}')

    def peer(self, peer_id, ports, peer_faults=(), coord_faults=(),
             pair=None, private=None, start=True, **kwargs):
        """
        Attach a peer; ``peer_faults`` wrap the peer's end of the pair,
        ``coord_faults`` the coordinator's.  Returns ``(peer, peer end,
        coordinator end)``.
        """
        c_end, p_end = (pair or base.link.socketpair)()
        if coord_faults or private is not None:
            c_end = faults.FaultTransport(c_end, coord_faults, base.pb,
                                          private=private)
        if peer_faults:
            p_end = faults.FaultTransport(p_end, peer_faults, base.pb)
        self.coord.attach(c_end)
        kwargs.setdefault('heartbeat_ms', 0)
        peer = base.link.PeerLink(p_end, peer_id, ports, **kwargs)
        self.links.append(peer)
        if start:
            peer.start(WAIT)
        return peer, p_end, c_end

    def dev(self, **kwargs):
        return self.peer('dev', self.dev_stub.ports(), **kwargs)

    def cpu(self, **kwargs):
        return self.peer('cpu', self.cpu_stub.ports(), **kwargs)


def F(action, match=None, **kwargs):
    return faults.Fault(action, match=match, **kwargs)


class DropTest(_FaultBase):
    """A frame lost on the way (section 10: a gap takes the link DOWN)."""

    def test_drop_request(self):
        cpu, p_end, _ = self.cpu(peer_faults=[F('drop', 'MSG_MMIO_READ_REQ')])
        self.dev()
        with self.assertRaises(base.link.LinkTimeout):
            cpu.mmio_read('bus', 0x10, 4, deadline_ms=200)
        self.assertEqual(self.dev_stub.served, 0)
        sess = self.coord.session('cpu')
        # the next frame shows the gap: the coordinator takes cpu DOWN
        exc = capture(lambda: cpu.mmio_read('bus', 0x10, 4))
        self.assertIsInstance(exc, base.link.LinkDown)
        self.assertTrue(sess.wait_down(WAIT))
        self.assertEqual(sess.down_reason, 'seq gap: 4 after 2')
        self.assertTrue(cpu.wait_down(WAIT))
        self.assertEqual(p_end.log, [('tx', 'drop', 'MSG_MMIO_READ_REQ', 3)])
        observe(self, 'drop request (peer -> coordinator)',
                f'requester LinkTimeout; target not called; next request '
                f'{type(exc).__name__}; coordinator DOWN '
                f'"{sess.down_reason}"')

    def test_drop_response(self):
        cpu, _, c_end = self.cpu(coord_faults=[F('drop', 'MSG_MMIO_READ_RSP')])
        self.dev()
        with self.assertRaises(base.link.LinkTimeout):
            cpu.mmio_read('bus', 0x10, 4, deadline_ms=200)
        self.assertEqual(self.dev_stub.served, 1)
        exc = capture(cpu.ping)
        self.assertIsInstance(exc, base.link.LinkDown)
        self.assertTrue(cpu.wait_down(WAIT))
        self.assertEqual(cpu.down_reason, 'seq gap: 3 after 1')
        self.assertEqual(c_end.acted, [1])
        observe(self, 'drop response (coordinator -> peer)',
                f'target served once; requester LinkTimeout; next frame: '
                f'requester DOWN "{cpu.down_reason}"')

    def test_drop_event(self):
        cpu, _, _ = self.cpu(peer_faults=[F('drop', 'MSG_GPIO_LEVEL')])
        self.dev()
        sess = self.coord.session('cpu')
        cpu.set_level('gpio_out', 1, True)
        time.sleep(0.1)
        self.assertFalse(sess.is_down)      # nothing shows the loss yet
        cpu.set_level('gpio_out', 1, False)
        self.assertTrue(sess.wait_down(WAIT))
        self.assertEqual(sess.down_reason, 'seq gap: 4 after 2')
        self.assertEqual(self.dev_stub.gpio, [])
        observe(self, 'drop event',
                'not seen until the next frame; that frame: coordinator '
                f'DOWN "{sess.down_reason}"; neither event delivered')

    def test_drop_last_event_heartbeat(self):
        # with nothing else to send, the next heartbeat PING shows the gap
        cpu, _, _ = self.cpu(peer_faults=[F('drop', 'MSG_GPIO_LEVEL')],
                             heartbeat_ms=50, heartbeat_misses=40)
        self.dev()
        sess = self.coord.session('cpu')
        start = time.monotonic()
        cpu.set_level('gpio_out', 1, True)
        self.assertTrue(sess.wait_down(WAIT))
        took = time.monotonic() - start
        self.assertTrue(sess.down_reason.startswith('seq gap'))
        self.assertTrue(cpu.wait_down(WAIT))
        observe(self, 'drop the last event (heartbeat on, 50 ms)',
                f'the next PING shows the gap: coordinator DOWN after '
                f'{took * 1000:.0f} ms')


class DuplicateTest(_FaultBase):
    """A frame delivered twice (section 10: discarded and counted)."""

    def test_duplicate_request(self):
        cpu, _, _ = self.cpu(peer_faults=[F('duplicate',
                                            'MSG_MMIO_WRITE_REQ')])
        self.dev()
        cpu.mmio_write('bus', 0x10, 4, 0x1234)
        self.assertEqual(cpu.mmio_read('bus', 0x10, 4), 0x1234)
        sess = self.coord.session('cpu')
        self.assertEqual(sess.stats['duplicate'], 1)
        self.assertEqual(self.dev_stub.served, 2)   # one write, one read
        self.assertFalse(cpu.is_down)
        observe(self, 'duplicate request',
                'second copy discarded by the coordinator (duplicate=1); '
                'the target served the write once; link up')

    def test_duplicate_response(self):
        cpu, _, _ = self.cpu(coord_faults=[F('duplicate',
                                             'MSG_MMIO_READ_RSP')])
        self.dev()
        self.dev_stub.regs[0x10] = 77
        self.assertEqual(cpu.mmio_read('bus', 0x10, 4), 77)
        self.assertTrue(wait_for(lambda: cpu.stats['duplicate'] == 1))
        self.assertEqual(cpu.stats['late'], 0)
        self.assertEqual(cpu.mmio_read('bus', 0x10, 4), 77)
        observe(self, 'duplicate response',
                'requester discards the copy by seq (duplicate=1, late=0); '
                'link up')

    def test_duplicate_event(self):
        cpu, _, _ = self.cpu(peer_faults=[F('duplicate', 'MSG_GPIO_LEVEL')])
        self.dev()
        cpu.set_level('gpio_out', 2, True)
        cpu.set_level('gpio_out', 2, False)
        with self.dev_stub.got:
            self.assertTrue(self.dev_stub.got.wait_for(
                lambda: len(self.dev_stub.gpio) == 2, WAIT))
        time.sleep(0.05)
        self.assertEqual([g[:2] for g in self.dev_stub.gpio],
                         [(2, True), (2, False)])
        self.assertEqual(self.coord.session('cpu').stats['duplicate'], 1)
        observe(self, 'duplicate event',
                'delivered once, in order; duplicate=1 at the coordinator')

    def test_duplicate_hello(self):
        cpu, _, _ = self.cpu(peer_faults=[F('duplicate', 'MSG_HELLO')])
        self.assertEqual(cpu.version, (1, 0))
        self.assertEqual(self.coord.session('cpu').stats['duplicate'], 1)
        observe(self, 'duplicate HELLO',
                'second HELLO discarded by seq; WELCOME as usual')


class ReorderTest(_FaultBase):
    """Two frames swapped (section 10: a reorder takes the link DOWN)."""

    def test_reorder_peer_to_coordinator(self):
        cpu, p_end, _ = self.cpu(peer_faults=[F('reorder',
                                                'MSG_GPIO_LEVEL')])
        self.dev()
        sess = self.coord.session('cpu')
        cpu.set_level('gpio_out', 0, True)
        cpu.set_level('gpio_out', 0, False)
        self.assertTrue(sess.wait_down(WAIT))
        self.assertEqual(sess.down_reason, 'seq gap: 4 after 2')
        self.assertEqual(self.dev_stub.gpio, [])
        self.assertEqual(p_end.log, [('tx', 'reorder', 'MSG_GPIO_LEVEL', 3)])
        observe(self, 'reorder (peer -> coordinator)',
                f'coordinator DOWN at the early frame "{sess.down_reason}"; '
                f'no event delivered')

    def test_reorder_coordinator_to_peer(self):
        # the dev end reorders what it reads: the first relayed event
        cpu, _, _ = self.cpu()
        dev, _, _ = self.dev(peer_faults=[F('reorder', 'MSG_GPIO_LEVEL',
                                            direction='rx')])
        cpu.set_level('gpio_out', 0, True)
        cpu.set_level('gpio_out', 0, False)
        self.assertTrue(dev.wait_down(WAIT))
        self.assertEqual(dev.down_reason, 'seq gap: 3 after 1')
        self.assertTrue(wait_for(lambda: any(p == 'dev'
                                             for p, _ in self.downs)))
        exc = capture(lambda: cpu.mmio_read('bus', 0, 4))
        self.assertIsInstance(exc, base.link.ClosedError)
        self.assertFalse(cpu.is_down)
        observe(self, 'reorder (coordinator -> peer)',
                f'receiving peer DOWN "{dev.down_reason}"; coordinator '
                f'detaches it (on_down); the other peer gets ERR_CLOSED and '
                f'stays up')


class SlowPeerTest(_FaultBase):
    """A slow link or a slow peer (deadlines and the heartbeat)."""

    def test_slow_within_deadline(self):
        self.cpu()
        cpu = self.links[0]
        self.dev(peer_faults=[F('delay', 'MSG_MMIO_READ_RSP', delay=0.2)])
        start = time.monotonic()
        self.assertEqual(cpu.mmio_read('bus', 0x10, 4, deadline_ms=2000), 0)
        took = time.monotonic() - start
        self.assertGreaterEqual(took, 0.2)
        observe(self, 'slow response within the deadline (0.2 s / 2 s)',
                f'answered after {took * 1000:.0f} ms; link up')

    def test_slow_past_deadline(self):
        cpu, _, _ = self.cpu()
        self.dev(peer_faults=[F('delay', 'MSG_MMIO_READ_RSP', delay=0.5)])
        dev_sess = self.coord.session('dev')
        with self.assertRaises(base.link.LinkTimeout):
            cpu.mmio_read('bus', 0x10, 4, deadline_ms=100)
        self.assertTrue(wait_for(lambda: dev_sess.stats['late'] == 1))
        self.assertEqual(cpu.mmio_read('bus', 0x10, 4), 0)
        observe(self, 'slow response past the deadline (0.5 s / 0.1 s)',
                'requester LinkTimeout; the late answer is dropped at the '
                'relay (late=1); link up, next request answered')


class SlowHeartbeatTest(_FaultBase):
    """A stalled peer against a 100 ms x 3 coordinator heartbeat."""

    heartbeat_ms = 100

    def test_slow_sender_heartbeat_down(self):
        # the dev's send of its answer stalls for 1.5 s: its pinger
        # cannot send either, so the coordinator (100 ms x 3) sees
        # silence and takes it DOWN; the relayed request fails ERR_CLOSED
        cpu, _, _ = self.cpu(heartbeat_ms=100, heartbeat_misses=50)
        dev, _, _ = self.dev(
            peer_faults=[F('delay', 'MSG_MMIO_READ_RSP', delay=1.5)],
            heartbeat_ms=100, heartbeat_misses=50)
        dev_sess = self.coord.session('dev')
        start = time.monotonic()
        exc = capture(lambda: cpu.mmio_read('bus', 0, 4, deadline_ms=5000))
        took = time.monotonic() - start
        self.assertIsInstance(exc, base.link.ClosedError)
        self.assertTrue(dev_sess.wait_down(WAIT))
        self.assertIn('heartbeat', dev_sess.down_reason)
        self.assertLess(took, 1.5)
        self.assertTrue(dev.wait_down(WAIT))
        self.assertFalse(cpu.is_down)
        observe(self, 'slow peer: send stalled 1.5 s (heartbeat 0.3 s)',
                f'coordinator DOWN "{dev_sess.down_reason.split(" (")[0]}"; '
                f'requester ClosedError after {took * 1000:.0f} ms; '
                f'stalled peer DOWN')

    def test_slow_reader_heartbeat_up(self):
        # the dev's reader stalls 0.8 s on a request but its pinger runs:
        # the heartbeat only proves the sender alive, so the coordinator
        # keeps the session; the request times out by its deadline
        cpu, _, _ = self.cpu(heartbeat_ms=100, heartbeat_misses=50)
        self.dev(peer_faults=[F('delay', 'MSG_MMIO_READ_REQ', delay=0.8,
                                direction='rx')],
                 heartbeat_ms=50, heartbeat_misses=60)
        dev_sess = self.coord.session('dev')
        with self.assertRaises(base.link.LinkTimeout):
            cpu.mmio_read('bus', 0, 4, deadline_ms=300)
        self.assertTrue(wait_for(lambda: dev_sess.stats['late'] == 1))
        self.assertFalse(dev_sess.is_down)
        self.assertEqual(cpu.mmio_read('bus', 0, 4), 0)
        observe(self, 'slow peer: reader stalled 0.8 s (heartbeat 0.3 s)',
                'session stays up (the stalled peer still PINGs); requester '
                'LinkTimeout; late answer dropped (late=1); next request '
                'answered')


class DisconnectTest(_FaultBase):
    """A transport that ends (section 10: DOWN; reconnect = new session)."""

    def test_target_disconnects_mid_request(self):
        cpu, _, _ = self.cpu()
        dev, _, _ = self.dev(peer_faults=[F('disconnect',
                                            'MSG_MMIO_READ_RSP')])
        exc = capture(lambda: cpu.mmio_read('bus', 0x10, 4))
        self.assertIsInstance(exc, base.link.ClosedError)
        self.assertTrue(dev.wait_down(WAIT))
        self.assertTrue(wait_for(lambda: [p for p, _ in self.downs] ==
                                 ['dev']))
        self.assertFalse(cpu.is_down)
        # reconnect: a new session, seq from 1, nothing replayed
        c_end, p_end = base.link.socketpair()
        self.coord.attach(c_end)
        dev2 = dev.reconnect(p_end)
        self.links.append(dev2)
        self.assertNotEqual(dev2.session_id, dev.session_id)
        self.assertEqual(dev2._tx_seq, 2)
        self.dev_stub.regs[0x10] = 5
        self.assertEqual(cpu.mmio_read('bus', 0x10, 4), 5)
        observe(self, 'disconnect: target ends while answering',
                f'requester {type(exc).__name__} ("{exc.detail}"); target '
                f'DOWN "{dev.down_reason}"; on_down; reconnect is a new '
                f'session and serves')

    def test_requester_disconnects(self):
        cpu, _, c_end = self.cpu(coord_faults=[F('disconnect',
                                                 'MSG_MMIO_READ_REQ',
                                                 direction='rx')])
        self.dev()
        start = time.monotonic()
        exc = capture(lambda: cpu.mmio_read('bus', 0, 4, deadline_ms=3000))
        took = time.monotonic() - start
        self.assertIsInstance(exc, base.link.LinkDown)
        self.assertLess(took, 2.0)
        self.assertTrue(wait_for(lambda: self.coord.session('cpu') is None))
        self.assertEqual(self.dev_stub.served, 0)
        self.assertEqual(c_end.log, [('rx', 'disconnect',
                                      'MSG_MMIO_READ_REQ', 3)])
        observe(self, 'disconnect: requester transport ends mid-request',
                f'outstanding request {type(exc).__name__} after '
                f'{took * 1000:.0f} ms (not the deadline); session detached')

    def test_disconnect_in_handshake(self):
        with self.assertRaises(base.link.LinkDown) as cm:
            self.cpu(coord_faults=[F('disconnect', 'MSG_HELLO',
                                     direction='rx')])
        self.assertNotIsInstance(cm.exception, base.link.Refused)
        self.assertTrue(wait_for(lambda: not self.coord._sessions))
        self.assertEqual(self.downs, [])
        observe(self, 'disconnect during the handshake',
                f'start() raises {type(cm.exception).__name__}; no session '
                f'left, no on_down (never admitted)')


class AuthTest(_FaultBase):
    """Authentication and handshake failures injected on the wire."""

    def refused(self, *args, **kwargs):
        with self.assertRaises(base.link.Refused) as cm:
            self.cpu(*args, **kwargs)
        self.assertTrue(self.links[-1].is_down)
        self.assertIsNone(self.coord.session('cpu'))
        return cm.exception

    @staticmethod
    def hello_edit(fn):
        return F('tamper', 'MSG_HELLO', edit=fn)

    def test_tampered_token(self):
        token = self.coord.issue_token('cpu')

        def spoil(env):
            env.hello.auth.credential = bytes(32)

        exc = self.refused(peer_faults=[self.hello_edit(spoil)],
                           auth=('token', token))
        self.assertEqual((exc.code, exc.reason), ('ERR_AUTH',
                                                  'token rejected'))
        # the issued token was not seen, so it is still valid
        cpu, _, _ = self.cpu(auth=('token', token))
        self.assertFalse(cpu.is_down)
        observe(self, 'auth: token altered in flight',
                'REFUSE ERR_AUTH "token rejected"; the real token is not '
                'consumed and is accepted afterwards')

    def test_none_on_shared_transport(self):
        exc = self.refused(private=False)
        self.assertEqual(exc.code, 'ERR_AUTH')
        self.assertIn('shared', exc.reason)
        cpu, _, _ = self.cpu(private=False, auth=('token', b'secret'))
        self.assertFalse(cpu.is_down)
        observe(self, 'auth: scheme none on a shared transport',
                f'REFUSE ERR_AUTH "{exc.reason}"; a token is accepted')

    def test_unknown_scheme(self):
        def scheme(env):
            env.hello.auth.scheme = 'kerberos'

        exc = self.refused(peer_faults=[self.hello_edit(scheme)])
        self.assertEqual(exc.code, 'ERR_AUTH')
        self.assertIn('unknown auth scheme', exc.reason)
        observe(self, 'auth: unknown scheme', f'REFUSE ERR_AUTH '
                f'"{exc.reason}"')

    def test_major_mismatch(self):
        def major(env):
            env.hello.major = 2

        exc = self.refused(peer_faults=[self.hello_edit(major)])
        self.assertEqual(exc.code, 'ERR_VERSION')
        observe(self, 'handshake: major altered to 2',
                f'REFUSE ERR_VERSION "{exc.reason}"')

    def test_peer_id_vs_certificate(self):
        import test_link_net as net  # pylint: disable=import-outside-toplevel
        net.require_pki()

        def rename(env):
            env.hello.peer_id = 'dev'

        listener = base.link.TlsListener('127.0.0.1', 0, net.server_ctx())
        try:
            self.coord.listen(listener)
            inner = base.link.tls_connect(*listener.address,
                                          net.client_ctx('cpu'))
            p_end = faults.FaultTransport(inner, [self.hello_edit(rename)],
                                          base.pb)
            peer = base.link.PeerLink(p_end, 'cpu', Cpu().ports(),
                                      auth=('tls', b''), heartbeat_ms=0)
            self.links.append(peer)
            with self.assertRaises(base.link.Refused) as cm:
                peer.start(WAIT)
        finally:
            self.coord.close()
        self.assertEqual(cm.exception.code, 'ERR_AUTH')
        self.assertIn("names 'cpu', not 'dev'", cm.exception.reason)
        observe(self, 'auth: peer id altered over TLS',
                f'REFUSE ERR_AUTH "{cm.exception.reason}"')


class ConformanceTest(_FaultBase):
    """Section 12 handshake-matrix items not covered by test_link.py."""

    def test_unknown_fields_and_caps(self):
        def extend(env):
            env.MergeFromString(UNKNOWN_FIELD)
            if env.type == base.pb.MSG_HELLO:
                env.hello.caps.add(name='x.future', version=9)

        # the coordinator end's rule never acts: its predicate keeps each
        # received header as the coordinator decoded it off the wire
        # (protobuf keeps unknown fields and serializes them again)
        received = []

        def keep(env):
            received.append(env.SerializeToString())
            return False

        cpu, p_end, _ = self.cpu(
            peer_faults=[F('tamper', edit=extend, count=None)],
            coord_faults=[F('drop', keep, direction='rx')])
        self.dev()
        self.assertNotIn('x.future', cpu.caps)
        self.assertEqual(cpu.caps, base.wire.CAPS)
        self.dev_stub.regs[0x10] = 9
        self.assertEqual(cpu.mmio_read('bus', 0x10, 4), 9)
        self.assertGreaterEqual(p_end.acted[0], 3)
        # HELLO, PORTS and the read request carried the field on the wire
        self.assertEqual(len(received), p_end.acted[0])
        self.assertTrue(all(UNKNOWN_FIELD in raw for raw in received))
        observe(self, 'unknown Envelope field and unknown capability',
                f'field on the wire in all {len(received)} frames and '
                f'ignored; capability left out of the intersection; '
                f'traffic served')

    def test_unknown_type(self):
        def retype(env):
            env.type = 99

        cpu, _, _ = self.cpu(peer_faults=[
            F('tamper', 'MSG_MMIO_READ_REQ', edit=retype),
            F('tamper', 'MSG_GPIO_LEVEL', edit=retype)])
        self.dev()
        with self.assertRaises(base.link.UnsupportedError):
            cpu.mmio_read('bus', 0, 4)
        cpu.set_level('gpio_out', 0, True)
        sess = self.coord.session('cpu')
        self.assertTrue(wait_for(lambda: sess.stats['dropped'] == 1))
        self.assertEqual(cpu.mmio_read('bus', 0, 4), 0)
        self.assertEqual(self.dev_stub.gpio, [])
        observe(self, 'unknown message type 99',
                'request: ERR_UNSUPPORTED; event: dropped and counted; '
                'link up')


class TransportMatrixTest(_FaultBase):
    """One fault scenario over every transport kind."""

    def scenario(self, pair, **kwargs):
        dup = [F('duplicate', 'MSG_MMIO_WRITE_REQ'),
               F('delay', 'MSG_MMIO_READ_REQ', delay=0.05)]
        cpu, p_end, _ = self.cpu(peer_faults=dup, pair=pair, **kwargs)
        self.dev(pair=pair, **kwargs)
        cpu.mmio_write('bus', 0x20, 4, 0xab)
        self.assertEqual(cpu.mmio_read('bus', 0x20, 4), 0xab)
        self.assertEqual(self.coord.session('cpu').stats['duplicate'], 1)
        self.assertEqual(p_end.acted, [1, 1])
        sess = self.coord.session('cpu')
        with p_end._lock:       # the reader iterates the rules under it
            p_end.faults.append(F('drop', 'MSG_GPIO_LEVEL'))
        cpu.set_level('gpio_out', 0, True)
        cpu.set_level('gpio_out', 0, False)
        self.assertTrue(sess.wait_down(WAIT))
        self.assertTrue(sess.down_reason.startswith('seq gap'))
        return sess.down_reason

    def record(self, kind, reason):
        observe(self, f'duplicate + delay + drop over {kind}',
                f'duplicate discarded, delayed read answered; drop: '
                f'coordinator DOWN "{reason}"')

    def test_loopback(self):
        self.record('loopback', self.scenario(base.link.loopback))

    def test_socketpair(self):
        self.record('socketpair', self.scenario(base.link.socketpair))

    def test_unix(self):
        tmp = tempfile.mkdtemp(prefix='pyqemu-u40-')
        path = os.path.join(tmp, 'link.sock')
        listener = base.link.UnixListener(path)
        try:
            def pair():
                p_end = base.link.unix_connect(path)
                return listener.accept(WAIT), p_end
            self.record('Unix socket', self.scenario(pair))
        finally:
            listener.close()
            shutil.rmtree(tmp, ignore_errors=True)

    def test_tls(self):
        import test_link_net as net  # pylint: disable=import-outside-toplevel
        net.require_pki()
        listener = base.link.TlsListener('127.0.0.1', 0, net.server_ctx())
        names = iter(('cpu', 'dev'))
        result = {}

        def pair():
            name = next(names)
            got = {}
            thread = threading.Thread(target=lambda: got.update(
                end=listener.accept(WAIT)))
            thread.start()
            p_end = base.link.tls_connect(*listener.address,
                                          net.client_ctx(name))
            thread.join(WAIT)
            return got['end'], p_end

        try:
            result['reason'] = self.scenario(pair, auth=('tls', b''))
        finally:
            listener.close()
        self.record('TCP/mutual TLS', result['reason'])


class FaultTransportTest(unittest.TestCase):
    """The wrapper on its own: rule checks, splitting, pass-through."""

    def test_rules(self):
        pb = base.pb
        for bad in (dict(action='explode'), dict(action='drop', direction='x'),
                    dict(action='delay'), dict(action='tamper'),
                    dict(action='drop', count=0),
                    dict(action='drop', match='MSG_NOPE')):
            with self.assertRaises(ValueError):
                faults.FaultTransport(base.link.loopback()[0],
                                      [faults.Fault(**bad)], pb)
        with self.assertRaises(ValueError):     # matching needs pb
            faults.FaultTransport(base.link.loopback()[0],
                                  [F('drop', 'MSG_PING')])
        observe(self, 'wrapper: rule checks',
                'bad action, direction, delay, edit, count and MsgType, '
                'and matching without pb: ValueError')

    def test_split_skip_count(self):
        a, b = base.link.loopback()
        tx = faults.FaultTransport(a, [F('drop', 'MSG_PING', skip=1,
                                         count=2)], base.pb)
        frames = []
        for seq in range(1, 6):
            env = base.wire.make(base.pb, 'MSG_PING', seq=seq, corr_id=seq)
            frames.append(base.wire.encode(env))
        data = b''.join(frames)
        tx.send(data[:7])          # a partial frame is held back
        tx.send(data[7:])
        got = [base.wire.decode(base.pb, b.read)[0].seq for _ in range(3)]
        self.assertEqual(got, [1, 4, 5])
        # broken framing passes through untouched
        tx.send(b'\xff\xff\xff\xff junk')
        self.assertEqual(b.read(9), b'\xff\xff\xff\xff junk')
        tx.close()
        self.assertEqual(b.read(1), b'')
        observe(self, 'wrapper: frame splitting, skip and count',
                'partial frame held until complete; frames 2-3 dropped; '
                'broken framing passed through; EOF after close')

    def test_tamper_undecodable(self):
        a, b = base.link.loopback()
        calls = []
        tx = faults.FaultTransport(
            a, [F('tamper', edit=lambda env: calls.append(env.seq),
                  count=None)], base.pb)
        bad = struct.pack('<IH', 4, 2) + b'\xff\xff'   # header: no decode
        good = base.wire.encode(base.wire.make(base.pb, 'MSG_PING', seq=1,
                                               corr_id=1))
        tx.send(bad + good)
        self.assertEqual(b.read(len(bad)), bad)
        self.assertEqual(base.wire.decode(base.pb, b.read)[0].seq, 1)
        self.assertEqual((calls, tx.acted), ([1], [1]))
        tx.close()
        observe(self, 'wrapper: tamper on an undecodable header',
                'frame passed untouched, edit not called, not counted; the '
                'next frame tampered')

    def test_delay_cut_by_close(self):
        a, b = base.link.loopback()
        rx = faults.FaultTransport(b, [F('delay', 'MSG_PING', delay=30,
                                         direction='rx')], base.pb)
        a.send(base.wire.encode(base.wire.make(base.pb, 'MSG_PING', seq=1,
                                               corr_id=1)))
        got = {}
        thread = threading.Thread(target=lambda: got.update(
            data=rx.read(4)))
        thread.start()
        self.assertTrue(wait_for(lambda: rx.log))   # in the delay now
        start = time.monotonic()
        rx.close()
        thread.join(WAIT)
        self.assertLess(time.monotonic() - start, WAIT)
        self.assertEqual(got['data'], b'')
        self.assertEqual(rx.log, [('rx', 'delay', 'MSG_PING', 1),
                                  ('rx', 'held_lost', 'MSG_PING', 1)])
        observe(self, 'wrapper: rx delay cut short by close',
                'reader returns end of stream at once; the delayed frame is '
                'not delivered and is logged held_lost')


def main():
    global faults  # pylint: disable=global-statement
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--gendir', help='protoc --python_out directory')
    parser.add_argument('--protoc', help='protoc to generate the schema')
    args, rest = parser.parse_known_args()
    reason = base.setup(args.gendir, args.protoc)
    if reason:
        print(f'SKIP: {reason}', file=sys.stderr)
        sys.exit(base.SKIP)
    # pylint: disable-next=import-outside-toplevel
    from pyqemu.link import faults as faults_mod
    faults = faults_mod
    ran = []

    class Result(unittest.TextTestResult):
        """Records the id of every test it runs."""

        def startTest(self, test):
            ran.append(test.id())
            super().startTest(test)

    prog = unittest.main(argv=[sys.argv[0]] + rest, exit=False,
                         testRunner=unittest.TextTestRunner(
                             verbosity=2, resultclass=Result))
    result = prog.result
    status = {}
    for test, _ in result.failures + result.errors:
        status[test.id()] = 'FAIL'
    for test, why in result.skipped:
        status[test.id()] = f'SKIP ({why})'
    # one row per test of the run; a test that failed before recording
    # its observation shows its id
    print(f'\nU40 fault cases (observed behaviour), {len(ran)} cases:',
          file=sys.stderr)
    for test_id in sorted(ran):
        case, text = OBSERVED.get(test_id, (test_id, 'no observation'))
        print(f'  {status.get(test_id, "PASS")}: {case}: {text}',
              file=sys.stderr)
    sys.exit(0 if result.wasSuccessful() else 1)


if __name__ == '__main__':
    main()
