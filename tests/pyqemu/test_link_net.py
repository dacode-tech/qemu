#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# The remote network link (pyqemu U38, D6 R2).
#
# The U37 scenario of test_link.py again over a Unix-domain socket and
# over TCP with mutual TLS, both through Coordinator.listen; then TLS and
# token authentication failures, the heartbeat (link DOWN, outstanding
# requests failed), the handshake timeout, deadlines, reconnect as a new
# session, and the relay's backpressure against slow and muted peers.
# No QEMU is involved.
#
# The TLS cases need the openssl command to make a throwaway test PKI
# (a CA, a server and client certificates; no real secret) in a
# temporary directory; without it, or if it fails, they are skipped.  The other
# prerequisites, and the exit code 77 when they are missing, are those
# of test_link.py.
#
# Usage: test_link_net.py [--gendir <build>] [--protoc <protoc>]
#                         [unittest args]

"""The remote network link (pyqemu U38)."""

import argparse
import contextlib
import os
import shutil
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import warnings
from unittest import mock

try:
    import resource
except ImportError:     # not POSIX
    resource = None

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))

# pylint: disable=wrong-import-position
import test_link as base    # noqa: E402
from test_link import (WAIT, Cpu, Dev, Raw, capture,  # noqa: E402
                       compose, link_threads, wait_for)

# pylint: disable=invalid-name,missing-function-docstring
# pylint: disable=protected-access

OPENSSL = shutil.which('openssl')
PKI = {}            # file name -> path, made once by make_pki()
PKI_ERROR = []      # why there is no PKI
# Upper bounds on waits that pass in milliseconds when unloaded; generous
# so that a loaded machine does not fail them.  Each still sits well
# below the request deadline or the hang it stands for.
SLOW = 4.0

_OPENSSL_CNF = """\
[req]
distinguished_name = dn
prompt = no
[dn]
CN = unused
[ca]
basicConstraints = critical,CA:TRUE
keyUsage = critical,keyCertSign,cRLSign
subjectKeyIdentifier = hash
[server]
basicConstraints = critical,CA:FALSE
keyUsage = critical,digitalSignature
extendedKeyUsage = serverAuth
subjectAltName = IP:127.0.0.1,DNS:localhost
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid
[client]
basicConstraints = critical,CA:FALSE
keyUsage = critical,digitalSignature
extendedKeyUsage = clientAuth
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid
"""


def make_pki():
    """
    A throwaway test PKI: the coordinator CA and server certificate,
    client certificates of 'cpu' and 'dev', and a rogue CA with its own
    'cpu' certificate.  EC P-256 keys, valid one day.
    """
    if PKI or PKI_ERROR:
        return
    if OPENSSL is None:
        PKI_ERROR.append('no openssl to make a test PKI')
        return
    tmp = tempfile.mkdtemp(prefix='pyqemu-u38-pki-')
    try:
        _make_pki(tmp)
    except (OSError, subprocess.CalledProcessError) as exc:
        detail = getattr(exc, 'stderr', b'') or b''
        PKI_ERROR.append(f'openssl could not make a test PKI: {exc} '
                         f'{detail.decode(errors="replace").strip()}')
        shutil.rmtree(tmp)
        return
    for name in os.listdir(tmp):
        PKI[name] = os.path.join(tmp, name)
    PKI['dir'] = tmp


def _make_pki(tmp):
    cnf = os.path.join(tmp, 'openssl.cnf')
    with open(cnf, 'w', encoding='ascii') as f:
        f.write(_OPENSSL_CNF)

    def run(*args):
        subprocess.run([OPENSSL, *args], check=True, cwd=tmp,
                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)

    key = ['-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:prime256v1',
           '-nodes']
    for ca in ('ca', 'rogue-ca'):
        run('req', '-x509', '-config', cnf, '-extensions', 'ca', *key,
            '-keyout', f'{ca}.key', '-out', f'{ca}.pem', '-days', '1',
            '-subj', f'/CN=link-test-{ca}')
    for name, cn, ca, ext in (('server', 'link-coordinator', 'ca', 'server'),
                              ('cpu', 'cpu', 'ca', 'client'),
                              ('dev', 'dev', 'ca', 'client'),
                              ('rogue-cpu', 'cpu', 'rogue-ca', 'client')):
        run('req', '-new', '-config', cnf, *key, '-keyout', f'{name}.key',
            '-out', f'{name}.csr', '-subj', f'/CN={cn}')
        run('x509', '-req', '-in', f'{name}.csr', '-CA', f'{ca}.pem',
            '-CAkey', f'{ca}.key', '-set_serial',
            str(int.from_bytes(os.urandom(8), 'big')), '-days', '1',
            '-extfile', cnf, '-extensions', ext, '-out', f'{name}.pem')


def require_pki():
    """Make the PKI or skip the calling test (in setUp)."""
    make_pki()
    if PKI_ERROR:
        raise unittest.SkipTest(PKI_ERROR[0])


def server_ctx():
    return base.link.tls_server_context(PKI['server.pem'], PKI['server.key'],
                                        PKI['ca.pem'])


def client_ctx(name='cpu', ca='ca.pem'):
    return base.link.tls_client_context(PKI[ca], PKI[f'{name}.pem'],
                                        PKI[f'{name}.key'])


class _ListenBase(base._LinkBase):
    """The U37 scenario with peers connecting to Coordinator.listen."""
    # pylint: disable=abstract-method,no-member

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='pyqemu-u38-')
        self.listener = self.make_listener()
        super().setUp()

    def make_listener(self):
        raise NotImplementedError

    def connect(self, peer_id):
        raise NotImplementedError

    def peer(self, peer_id, ports, clock=None, **kwargs):
        if not self.coord._listeners:
            self.coord.listen(self.listener)
        peer = base.link.PeerLink(self.connect(peer_id), peer_id, ports,
                                  clock=clock, **self.auth(), **kwargs)
        self.links.append(peer)
        return peer.start(WAIT)

    def auth(self):
        return {}

    def tearDown(self):
        try:
            super().tearDown()
        finally:
            shutil.rmtree(self.tmp, ignore_errors=True)

    def test_reconnect(self):
        # a new session over a new connection, auth as before
        self.cpu.mmio_write('bus', 0x10, 4, 7)
        self.dev.close()
        self.assertTrue(wait_for(lambda: self.coord.session('dev') is None))
        with self.assertRaises(base.link.ClosedError):
            self.cpu.mmio_read('bus', 0x10, 4)
        dev2 = self.dev.reconnect(self.connect('dev'))
        self.links.append(dev2)
        self.assertNotEqual(dev2.session_id, self.dev.session_id)
        self.assertEqual(dev2._tx_seq, 2)
        self.assertEqual(self.cpu.mmio_read('bus', 0x10, 4), 7)


class LinkUnixTest(_ListenBase, unittest.TestCase):
    """The scenario over an owner-only Unix-domain socket (auth
    "none")."""

    def make_listener(self):
        self.path = os.path.join(self.tmp, 'link.sock')
        return base.link.UnixListener(self.path)

    def connect(self, peer_id):
        return base.link.unix_connect(self.path)

    def test_unix_socket_file(self):
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)
        self.assertTrue(stat.S_ISSOCK(os.stat(self.path).st_mode))
        # an existing file is never replaced
        with self.assertRaises(OSError):
            base.link.UnixListener(self.path)
        self.coord.close()
        self.assertFalse(os.path.exists(self.path))


class UnixAuthTest(unittest.TestCase):
    """What a Unix socket's mode and the peer's uid allow."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='pyqemu-u38-')
        self.path = os.path.join(self.tmp, 'link.sock')
        self.coord = base.link.Coordinator()
        compose(self.coord)
        self.links = []

    def tearDown(self):
        self.coord.close()
        for peer in self.links:
            peer.close()
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.assertTrue(wait_for(lambda: not link_threads()),
                        f'threads left: {link_threads()}')

    def start(self, auth=('none', b'')):
        peer = base.link.PeerLink(base.link.unix_connect(self.path), 'cpu',
                                  Cpu().ports(), auth=auth)
        self.links.append(peer)
        return peer.start(WAIT)

    def test_shared_mode_needs_token(self):
        listener = base.link.UnixListener(self.path, mode=0o660)
        self.assertFalse(listener.private)
        self.coord.listen(listener)
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o660)
        with self.assertRaises(base.link.Refused) as cm:
            self.start()
        self.assertEqual(cm.exception.code, 'ERR_AUTH')
        peer = self.start(auth=('token', self.coord.issue_token('cpu')))
        self.assertFalse(peer.is_down)

    def test_require_token_override(self):
        # attach(allow_none=True) on a shared transport lifts the "none"
        # refusal but never require_token
        listener = base.link.UnixListener(self.path, mode=0o660)
        try:
            def attach():
                peer_end = base.link.unix_connect(self.path)
                self.coord.attach(listener.accept(WAIT), allow_none=True)
                return peer_end

            def start(auth):
                peer = base.link.PeerLink(attach(), 'cpu', Cpu().ports(),
                                          auth=auth)
                self.links.append(peer)
                return peer.start(WAIT)

            self.coord.require_token = True
            with self.assertRaises(base.link.Refused) as cm:
                start(('none', b''))
            self.assertIn('requires a token', cm.exception.reason)
            self.assertFalse(
                start(('token', self.coord.issue_token('cpu'))).is_down)
        finally:
            listener.close()

    @unittest.skipUnless(hasattr(socket, 'SO_PEERCRED'), 'no SO_PEERCRED')
    def test_other_uid_rejected(self):
        listener = base.link.UnixListener(self.path)
        self.assertTrue(listener.private)
        listener._uid = os.getuid() + 1     # as if another user connects
        self.coord.listen(listener)
        with self.assertRaises(base.link.LinkDown):
            self.start()
        self.assertTrue(wait_for(
            lambda: self.coord.stats.get('rejected', 0) == 1))
        self.assertEqual(self.coord._sessions, [])
        # this uid is accepted
        listener._uid = os.getuid()
        self.assertFalse(self.start().is_down)


class LinkTlsTest(_ListenBase, unittest.TestCase):
    """The scenario over TCP with mutual TLS (auth "tls")."""

    def setUp(self):
        require_pki()
        super().setUp()

    def make_listener(self):
        return base.link.TlsListener('127.0.0.1', 0, server_ctx())

    def connect(self, peer_id):
        return base.link.tls_connect(*self.listener.address,
                                     client_ctx(peer_id))

    def auth(self):
        return {'auth': ('tls', b'')}

    def test_tls_identity(self):
        sess = self.coord.wait_peer('cpu')
        self.assertEqual(sess._transport.kind, 'tls')
        self.assertEqual(sess._transport.identity, 'cpu')
        self.assertFalse(sess.allow_none)
        # the peer verified the coordinator's certificate
        self.assertEqual(self.cpu._transport.identity, 'link-coordinator')


class TlsAuthTest(unittest.TestCase):
    """Rejected TLS handshakes, certificate identity and tokens."""

    def setUp(self):
        require_pki()
        self.coord = base.link.Coordinator()
        compose(self.coord)
        self.listener = base.link.TlsListener('127.0.0.1', 0, server_ctx())
        self.coord.listen(self.listener)
        self.links = []

    def tearDown(self):
        self.coord.close()
        for peer in self.links:
            peer.close()
        self.assertTrue(wait_for(lambda: not link_threads()),
                        f'threads left: {link_threads()}')

    def start(self, peer_id='cpu', ctx=None, auth=('tls', b''), **kwargs):
        transport = base.link.tls_connect(*self.listener.address,
                                          ctx or client_ctx(peer_id),
                                          **kwargs)
        peer = base.link.PeerLink(transport, peer_id, Cpu().ports(),
                                  auth=auth)
        self.links.append(peer)
        return peer.start(WAIT)

    def assertRefused(self, code, *args, **kwargs):
        with self.assertRaises(base.link.Refused) as cm:
            self.start(*args, **kwargs)
        self.assertEqual(cm.exception.code, code)
        self.assertTrue(self.links[-1].is_down)
        return cm.exception

    def assertTlsRejected(self, ctx):
        # TLS 1.3: the client's handshake ends before the server checks
        # the client certificate, so the failure shows at the first read
        with self.assertRaises(base.link.LinkDown) as cm:
            self.start(ctx=ctx)
        self.assertNotIsInstance(cm.exception, base.link.Refused)
        self.assertTrue(wait_for(
            lambda: self.coord.stats.get('tls_failed', 0) == 1))
        self.assertIsNone(self.coord.session('cpu'))

    def test_missing_client_cert(self):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_verify_locations(PKI['ca.pem'])
        self.assertTlsRejected(ctx)

    def test_rogue_client_cert(self):
        self.assertTlsRejected(base.link.tls_client_context(
            PKI['ca.pem'], PKI['rogue-cpu.pem'], PKI['rogue-cpu.key']))

    def test_untrusted_server(self):
        # the peer trusts another CA: its own handshake fails, typed
        with self.assertRaises(base.link.TlsError):
            self.start(ctx=client_ctx('cpu', ca='rogue-ca.pem'))
        # the coordinator's certificate does not name this host
        with self.assertRaises(base.link.TlsError):
            self.start(server_hostname='other.example')
        self.assertTrue(wait_for(
            lambda: self.coord.stats.get('tls_failed', 0) == 2))

    def test_contexts_must_authenticate(self):
        with self.assertRaises(ValueError):
            base.link.TlsListener('127.0.0.1', 0,
                                  ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER))
        loose = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        loose.check_hostname = False
        loose.verify_mode = ssl.CERT_NONE
        with self.assertRaises(ValueError):
            base.link.tls_connect(*self.listener.address, loose)
        address = self.listener.address
        # a floor below TLS 1.2 (the stdlib default included) ...
        for version in (ssl.TLSVersion.TLSv1, ssl.TLSVersion.TLSv1_1,
                        ssl.TLSVersion.MINIMUM_SUPPORTED):
            weak, weak_client = server_ctx(), client_ctx()
            with warnings.catch_warnings():     # TLSv1/1.1 are deprecated
                warnings.simplefilter('ignore', DeprecationWarning)
                weak.minimum_version = version
                weak_client.minimum_version = version
            with self.assertRaises(ValueError):
                base.link.TlsListener('127.0.0.1', 0, weak)
            with self.assertRaises(ValueError):
                base.link.tls_connect(*address, weak_client)
        # ... the other side's context ...
        client_shaped = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        client_shaped.minimum_version = ssl.TLSVersion.TLSv1_2
        with self.assertRaises(ValueError):
            base.link.TlsListener('127.0.0.1', 0, client_shaped)
        client_shaped.check_hostname = False
        with self.assertRaises(ValueError):
            base.link.TlsListener('127.0.0.1', 0, client_shaped)
        with self.assertRaises(ValueError):
            base.link.tls_connect(*address, server_ctx())
        # ... and a timeout that is no positive number
        for bad in (0, -1, float('nan'), float('inf'), None, True, '1'):
            with self.assertRaises(ValueError):
                base.link.TlsListener('127.0.0.1', 0, server_ctx(),
                                      handshake_timeout=bad)
            with self.assertRaises(ValueError):
                base.link.tls_connect(*address, client_ctx(), timeout=bad)
        # nothing reached the listener
        self.assertEqual(self.coord.stats.get('rejected', 0), 0)
        self.assertEqual(self.coord.stats.get('tls_failed', 0), 0)
        # TLS 1.3 only is above the floor
        strict = server_ctx()
        strict.minimum_version = ssl.TLSVersion.TLSv1_3
        base.link.TlsListener('127.0.0.1', 0, strict).close()

    def test_identity(self):
        # dev's certificate does not authorize peer id cpu
        exc = self.assertRefused('ERR_AUTH', 'cpu', ctx=client_ctx('dev'))
        self.assertIn("names 'dev'", exc.reason)
        # "none" is for private transports only
        self.assertRefused('ERR_AUTH', 'cpu', auth=('none', b''))
        peer = self.start('cpu')
        self.assertEqual(peer.version, (1, 0))

    def test_tls_scheme_needs_tls(self):
        c_end, p_end = base.link.socketpair()
        self.coord.attach(c_end)
        peer = base.link.PeerLink(p_end, 'cpu', [], auth=('tls', b''))
        self.links.append(peer)
        with self.assertRaises(base.link.Refused) as cm:
            peer.start(WAIT)
        self.assertEqual(cm.exception.code, 'ERR_AUTH')

    def test_tokens(self):
        token = self.coord.issue_token('cpu')
        self.assertEqual(len(token), 32)
        self.assertRefused('ERR_AUTH', 'cpu', auth=('token', b'x' * 32))
        # a token is bound to its peer id ...
        self.assertRefused('ERR_AUTH', 'dev', auth=('token', token))
        # ... and single-use: the refused HELLO consumed it
        self.assertRefused('ERR_AUTH', 'cpu', auth=('token', token))
        stale = self.coord.issue_token('cpu', ttl_ms=1)
        time.sleep(0.01)
        self.assertRefused('ERR_AUTH', 'cpu', auth=('token', stale))
        token = self.coord.issue_token('cpu')
        peer = self.start('cpu', auth=('token', token))
        self.assertEqual(sorted(peer.bound)[0], 'bus')
        with self.assertRaises(ValueError):
            self.coord.issue_token('cpu', ttl_ms=0)

    def test_require_token(self):
        self.coord.require_token = True
        # a certificate alone no longer authenticates ...
        exc = self.assertRefused('ERR_AUTH', 'cpu')
        self.assertIn('requires a token', exc.reason)
        # ... a token does not replace the certificate's CN check, and
        # that refusal comes first: it does not consume the token ...
        token = self.coord.issue_token('cpu')
        exc = self.assertRefused('ERR_AUTH', 'cpu', ctx=client_ctx('dev'),
                                 auth=('token', token))
        self.assertIn("names 'dev'", exc.reason)
        # ... both together do, with the same token
        peer = self.start('cpu', auth=('token', token))
        self.assertFalse(peer.is_down)
        # private transports keep "none"
        c_end, p_end = base.link.socketpair()
        self.coord.attach(c_end)
        dev = base.link.PeerLink(p_end, 'dev', Dev().ports())
        self.links.append(dev)
        self.assertFalse(dev.start(WAIT).is_down)

    def test_close_aborts_handshake(self):
        # a client that connects and never speaks TLS holds a handshake
        # thread until the handshake timeout (10 s) or close
        sock = socket.create_connection(self.listener.address)
        try:
            self.assertTrue(wait_for(lambda: any(
                t.name == 'link-accept' for t in link_threads())))
            start = time.monotonic()
            self.coord.close()
            self.assertLess(time.monotonic() - start, SLOW)
            self.assertTrue(wait_for(lambda: not link_threads()))
        finally:
            sock.close()

    def test_handshake_timeout_is_rejected(self):
        # a silent client is no TLS failure: the handshake timeout (an
        # OSError) counts as rejected
        listener = base.link.TlsListener('127.0.0.1', 0, server_ctx(),
                                         handshake_timeout=0.2)
        self.coord.listen(listener)
        with socket.create_connection(listener.address) as sock:
            self.assertTrue(wait_for(
                lambda: self.coord.stats.get('rejected', 0) == 1, SLOW))
            sock.settimeout(SLOW)
            self.assertEqual(sock.recv(1), b'')     # closed by the listener
        self.assertEqual(self.coord.stats.get('tls_failed', 0), 0)

    def test_wrap_failure(self):
        # an unexpected error after the handshake closes the connection,
        # frees the handshake slot and keeps the accept loop running,
        # however often it happens (more than the 16 slots)
        real = base.link.transport.TlsTransport

        def transport(tls):     # fails at the listener only
            if threading.current_thread().name == 'link-accept':
                raise RuntimeError('unexpected')
            return real(tls)

        with mock.patch.object(base.link.transport, 'TlsTransport',
                               side_effect=transport), \
             self.assertLogs('pyqemu.link', 'ERROR'):
            for n in range(20):
                with self.assertRaises(base.link.LinkDown):
                    self.start()
                self.assertTrue(wait_for(
                    lambda n=n: self.coord.stats.get('rejected', 0) == n + 1))
        self.assertEqual(self.coord.stats.get('tls_failed', 0), 0)
        self.assertTrue(wait_for(lambda: sum(
            t.name == 'link-accept' for t in link_threads()) == 0))
        self.assertFalse(self.start().is_down)
        self.assertTrue(any(t.name.startswith('link-listen')
                            for t in link_threads()))


@contextlib.contextmanager
def high_fds(above=1024):
    """
    Hold dummy descriptors so that the next sockets get numbers of at
    least ``above`` (beyond select's FD_SETSIZE); skip the test if the
    descriptor limit does not allow it.  Restores the limit and closes
    the dummies on exit.
    """
    if resource is None or not os.path.exists(os.devnull):
        raise unittest.SkipTest('no POSIX descriptor limit')
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    want = above + 256
    if soft != resource.RLIM_INFINITY and soft < want:
        if hard != resource.RLIM_INFINITY and hard < want:
            raise unittest.SkipTest(f'descriptor limit {hard} < {want}')
        resource.setrlimit(resource.RLIMIT_NOFILE, (want, hard))
    dummies = []
    try:
        while not dummies or dummies[-1] < above:
            dummies.append(os.open(os.devnull, os.O_RDONLY))
        yield
    finally:
        for fd in dummies:
            os.close(fd)
        resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))


class HighFdTest(unittest.TestCase):
    """Listeners and TLS transports on descriptors >= 1024, which
    select.select cannot wait for."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='pyqemu-u38-')
        self.coord = base.link.Coordinator()
        compose(self.coord)
        self.links = []

    def tearDown(self):
        self.coord.close()
        for peer in self.links:
            peer.close()
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.assertTrue(wait_for(lambda: not link_threads()),
                        f'threads left: {link_threads()}')

    def test_listener_accept(self):
        path = os.path.join(self.tmp, 'link.sock')
        with high_fds():
            listener = base.link.UnixListener(path)
            self.assertGreaterEqual(listener._sock.fileno(), 1024)
            # a direct accept times out cleanly ...
            self.assertIsNone(listener.accept(0.01))
            # ... and the coordinator's accept loop admits a peer
            self.coord.listen(listener)
            peer = base.link.PeerLink(base.link.unix_connect(path), 'cpu',
                                      Cpu().ports())
            self.links.append(peer)
            self.assertFalse(peer.start(WAIT).is_down)
            self.assertEqual(self.coord.stats.get('rejected', 0), 0)

    def test_tls_io(self):
        require_pki()
        listener = base.link.TlsListener('127.0.0.1', 0, server_ctx())
        try:
            with high_fds():
                got = {}
                thread = threading.Thread(target=lambda: got.update(
                    t=listener.accept(WAIT)))
                thread.start()
                client = base.link.tls_connect(*listener.address,
                                               client_ctx())
                thread.join(WAIT)
                server = got['t']
                self.assertGreaterEqual(client._sock.fileno(), 1024)
                self.assertGreaterEqual(server._sock.fileno(), 1024)
                try:
                    self._tls_io(client, server)
                finally:
                    client.close()
                    server.close()
        finally:
            listener.close()

    def _tls_io(self, client, server):
        # 4 MiB, far more than the socket buffers: the writer waits for
        # writability while the reader drains
        data = os.urandom(4 << 20)
        sender = threading.Thread(target=client.send, args=(data,))
        sender.start()
        self.assertEqual(server.read(len(data)), data)
        sender.join(WAIT)
        self.assertFalse(sender.is_alive())
        # a reader idle on an empty socket waits rather than spins
        got = []
        reader = threading.Thread(target=lambda: got.append(server.read(1)))
        cpu = time.process_time()
        reader.start()
        time.sleep(1.0)
        spent = time.process_time() - cpu
        client.send(b'x')
        reader.join(WAIT)
        self.assertEqual(got, [b'x'])
        self.assertLess(spent, 0.5, 'the idle TLS reader busy-polls')


class _RawPeer:  # pylint: disable=too-few-public-methods
    """A hand-driven peer over a socketpair: handshake, then it reads
    nothing more (a muted peer)."""

    def __init__(self, coord, peer_id, decls):
        a, b = socket.socketpair()
        for sock in (a, b):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 16384)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 16384)
        self.sess = coord.attach(base.link.SocketTransport(a, private=True))
        self.sock = b
        self.raw = Raw(b)
        hello = base.SessionTest.hello(peer_id=peer_id)
        self.raw.send(hello)
        ports = base.wire.make(base.pb, 'MSG_PORTS')
        for name, kind, direction in decls:
            ports.ports.decls.add(name=name, kind=kind, dir=direction)
        self.raw.send(ports)
        self.welcome = self.raw.recv()[0]
        assert self.welcome.type == base.pb.MSG_WELCOME

    def close(self):
        self.sock.close()


class HeartbeatTest(unittest.TestCase):
    """Heartbeat loss, handshake timeout, deadlines."""

    def setUp(self):
        self.downs = []
        self.links = []
        self.raws = []
        self.coord = None
        self.raw = None

    def tearDown(self):
        if self.coord is not None:
            self.coord.close()
        for peer in self.links:
            peer.close()
        for raw in self.raws:
            raw.close()
        self.assertTrue(wait_for(lambda: not link_threads()),
                        f'threads left: {link_threads()}')

    def make_coord(self, **kwargs):
        self.coord = base.link.Coordinator(
            on_down=lambda peer, reason: self.downs.append((peer, reason)),
            **kwargs)
        compose(self.coord)
        return self.coord

    def start(self, peer_id, ports, **kwargs):
        c_end, p_end = base.link.socketpair()
        self.coord.attach(c_end)
        peer = base.link.PeerLink(p_end, peer_id, ports, **kwargs)
        self.links.append(peer)
        return peer.start(WAIT)

    def test_config(self):
        for kwargs in ({'heartbeat_ms': -1}, {'heartbeat_misses': 0},
                       {'heartbeat_ms': 0.5}, {'max_relay': 0},
                       {'max_queue_bytes': 1024}, {'max_deadline_ms': 0},
                       {'handshake_timeout_ms': 0}):
            with self.assertRaises(ValueError):
                base.link.Coordinator(**kwargs)
        c_end, p_end = base.link.socketpair()
        with self.assertRaises(ValueError):
            base.link.PeerLink(p_end, 'cpu', [], heartbeat_misses=0)
        c_end.close()
        p_end.close()

    def test_healthy(self):
        # PINGs every 30 ms; the DOWN window (here 3 s) is far longer, so
        # a scheduler stall does not end a healthy link
        config = {'heartbeat_ms': 30, 'heartbeat_misses': 100}
        self.make_coord(**config)
        dev = self.start('dev', Dev().ports(), **config)
        cpu = self.start('cpu', Cpu().ports(), **config)
        ends = (dev, cpu, self.coord.session('dev'),
                self.coord.session('cpu'))
        self.assertTrue(wait_for(lambda: all(
            end.stats['ping'] > 3 and end.stats['pong'] > 3
            for end in ends), 5 * SLOW))
        for end in ends:
            self.assertFalse(end.is_down)
            self.assertEqual(end.stats['late'], 0)
        self.assertEqual(cpu.mmio_read('bus', 0, 4), 0)

    def test_slow_handler(self):
        # a handler longer than the window is not a dead link.  Only dev,
        # whose reader runs the handler, has the short window (150 ms);
        # the other ends have 2 s, so a scheduler stall does not matter
        lenient = {'heartbeat_ms': 50, 'heartbeat_misses': 40}
        self.make_coord(**lenient)
        dev_stub = Dev()
        dev_stub.slow = 0.4
        dev = self.start('dev', dev_stub.ports(), heartbeat_ms=50)
        cpu = self.start('cpu', Cpu().ports(), **lenient)
        self.assertEqual(cpu.mmio_read('bus', Dev.SLOW_ADDR, 4,
                                       deadline_ms=2000), 0)
        for end in (dev, cpu, self.coord.session('dev')):
            self.assertFalse(end.is_down)
        self.assertEqual(self.downs, [])

    def mute_coordinator(self, transport):
        """A peer 'cpu' on ``transport`` whose coordinator (the raw
        socket end) WELCOMEs it and then sends nothing more."""
        peer = base.link.PeerLink(transport, 'cpu', Cpu().ports(),
                                  heartbeat_ms=50, heartbeat_misses=3)
        self.links.append(peer)
        thread = threading.Thread(target=peer.start, args=(WAIT,))
        thread.start()
        self.raw.recv()     # HELLO
        self.raw.recv()     # PORTS
        welcome = base.wire.make(base.pb, 'MSG_WELCOME')
        welcome.welcome.major = 1
        welcome.welcome.ports.add(name='bus', kind=base.pb.PORT_MMIO, id=1)
        welcome.welcome.caps.add(name='port.mmio', version=1)
        self.raw.send(welcome)
        thread.join(WAIT)
        self.assertEqual(peer.bound, {'bus': 1})
        return peer

    def raw_pair(self):
        a, b = socket.socketpair()
        self.raw = Raw(a)
        self.raws.append(a)
        return b

    def test_peer_detects_mute_coordinator(self):
        peer = self.mute_coordinator(
            base.link.SocketTransport(self.raw_pair(), private=True))
        start = time.monotonic()
        # an outstanding request fails at DOWN, long before its deadline
        with self.assertRaises(base.link.LinkDown):
            peer.mmio_read('bus', 0, 4, deadline_ms=30000)
        # (no lower bound: the 150 ms window runs from the WELCOME, which
        # a loaded machine may deliver well before this point)
        self.assertLess(time.monotonic() - start, SLOW)
        self.assertTrue(peer.down_reason.startswith('heartbeat:'))
        self.assertEqual(peer.stats['heartbeat_down'], 1)
        self.assertGreaterEqual(peer.stats['ping'], 1)

    def test_blocked_send(self):
        # the coordinator freezes: every write to it blocks until the
        # transport is closed.  An application send holds the send lock
        # and a PING may block too; the heartbeat must still go DOWN.
        frozen = threading.Event()
        closed = threading.Event()

        class Frozen(base.link.SocketTransport):
            """Writes block once ``frozen`` is set, until close."""
            def send(self, data):
                if frozen.is_set():
                    closed.wait()
                    raise BrokenPipeError('closed while blocked')
                super().send(data)

            def close(self):
                closed.set()
                super().close()

        peer = self.mute_coordinator(Frozen(self.raw_pair(), private=True))
        frozen.set()
        got = {}
        thread = threading.Thread(target=lambda: got.update(exc=capture(
            lambda: peer.mmio_write('bus', 0, 4, 1, deadline_ms=30000))))
        thread.start()
        thread.join(SLOW)
        self.assertFalse(thread.is_alive(), 'the blocked send never ended')
        self.assertIsInstance(got['exc'], base.link.LinkDown)
        self.assertTrue(peer.down_reason.startswith('heartbeat:'))
        self.assertTrue(closed.is_set())

    def test_coordinator_detects_mute_peer(self):
        self.make_coord(heartbeat_ms=50)
        cpu = self.start('cpu', Cpu().ports(), heartbeat_ms=50)
        dev = _RawPeer(self.coord, 'dev',
                       [('regs', base.pb.PORT_MMIO, base.pb.DIR_IN)])
        self.raws.append(dev)
        start = time.monotonic()
        # the request relayed to the mute peer fails ERR_CLOSED at DOWN
        with self.assertRaises(base.link.ClosedError):
            cpu.mmio_read('bus', 0, 4, deadline_ms=30000)
        self.assertLess(time.monotonic() - start, SLOW)
        self.assertTrue(dev.sess.is_down)
        self.assertTrue(dev.sess.down_reason.startswith('heartbeat:'))
        self.assertEqual(self.downs[0][0], 'dev')
        self.assertIsNone(self.coord.session('dev'))
        self.assertFalse(cpu.is_down)

    def test_handshake_timeout(self):
        # far shorter than the heartbeat: the session wakes for it
        self.make_coord(handshake_timeout_ms=150, heartbeat_ms=60000)
        a, b = socket.socketpair()
        self.raws.append(b)
        start = time.monotonic()
        sess = self.coord.attach(base.link.SocketTransport(a, private=True))
        self.assertTrue(sess.wait_down(SLOW))
        self.assertGreaterEqual(time.monotonic() - start, 0.15)
        self.assertIn('handshake timeout', sess.down_reason)
        self.assertEqual(self.downs, [])    # never admitted

    def test_relay_expiry_cadence(self):
        # a relayed deadline far shorter than the heartbeat expires on
        # time toward a target that never answers
        self.make_coord(heartbeat_ms=60000, max_deadline_ms=200)
        dev = _RawPeer(self.coord, 'dev',
                       [('regs', base.pb.PORT_MMIO, base.pb.DIR_IN)])
        self.raws.append(dev)
        cpu = self.start('cpu', Cpu().ports(), heartbeat_ms=0)
        start = time.monotonic()
        with self.assertRaises(base.link.LinkTimeout) as cm:
            cpu.mmio_read('bus', 0, 4, deadline_ms=30000)
        self.assertIn('expired', cm.exception.detail)
        self.assertLess(time.monotonic() - start, SLOW)
        self.assertEqual(dev.sess.stats['expired'], 1)
        self.assertEqual(dev.sess.relay, {})

    def test_deadline_cap(self):
        # the coordinator caps a relayed deadline and answers ERR_TIMEOUT
        # at the next tick or at the late answer, whichever comes first
        self.make_coord(max_deadline_ms=200)
        dev_stub = Dev()
        dev_stub.slow = 0.6
        self.start('dev', dev_stub.ports())
        cpu = self.start('cpu', Cpu().ports())
        start = time.monotonic()
        with self.assertRaises(base.link.LinkTimeout) as cm:
            cpu.mmio_read('bus', Dev.SLOW_ADDR, 4, deadline_ms=30000)
        self.assertIn('expired', cm.exception.detail)
        self.assertLess(time.monotonic() - start, SLOW)
        dev_sess = self.coord.session('dev')
        self.assertEqual(dev_sess.stats['expired'], 1)
        self.assertTrue(wait_for(lambda: dev_sess.stats['late'] == 1))
        dev_stub.slow = 0
        self.assertEqual(cpu.mmio_read('bus', Dev.SLOW_ADDR, 4), 0)


class ReconnectTest(unittest.TestCase):
    """A peer's new session after DOWN: new HELLO, seq from 1, nothing
    replayed, its ports bound again."""

    def setUp(self):
        self.downs = []
        self.coord = base.link.Coordinator(
            on_down=lambda peer, reason: self.downs.append((peer, reason)))
        compose(self.coord)
        self.links = []

    def tearDown(self):
        self.coord.close()
        for peer in self.links:
            peer.close()
        self.assertTrue(wait_for(lambda: not link_threads()),
                        f'threads left: {link_threads()}')

    def transport(self):
        c_end, p_end = base.link.socketpair()
        self.coord.attach(c_end)
        return p_end

    def test_reconnect(self):
        dev_stub = Dev()
        dev = base.link.PeerLink(self.transport(), 'dev', dev_stub.ports())
        self.links.append(dev)
        dev.start(WAIT)
        cpu = base.link.PeerLink(self.transport(), 'cpu', Cpu().ports())
        self.links.append(cpu)
        cpu.start(WAIT)
        cpu.mmio_write('bus', 0x10, 4, 1)
        spare = self.transport()
        with self.assertRaises(base.link.LinkError):
            dev.reconnect(spare)                # still up
        spare.close()
        # dev dies with a request in flight: closed once the read runs,
        # which holds until the session is DOWN
        calls = []
        entered = threading.Event()

        def read(addr, size):  # pylint: disable=unused-argument
            calls.append(addr)
            entered.set()
            wait_for(lambda: dev.is_down, SLOW)
            return 0

        def close_dev():
            entered.wait(SLOW)
            dev.close()

        dev.ports['regs'].read = read
        closer = threading.Thread(target=close_dev)
        closer.start()
        try:
            with self.assertRaises(base.link.ClosedError):
                cpu.mmio_read('bus', Dev.SLOW_ADDR, 4, deadline_ms=30000)
        finally:
            entered.set()
            closer.join(SLOW)
        self.assertTrue(wait_for(lambda: self.downs))
        self.assertEqual(self.downs[0][0], 'dev')
        old_session = dev.session_id
        # the new session (same port objects) counts the real handler
        dev.ports['regs'].read = lambda addr, size: (
            calls.append(addr), dev_stub.read(addr, size))[1]
        start = time.monotonic()
        dev2 = dev.reconnect(self.transport())
        self.links.append(dev2)
        self.assertLess(time.monotonic() - start, SLOW)
        self.assertIsNot(dev2, dev)
        self.assertTrue(dev.is_down)
        self.assertNotEqual(dev2.session_id, old_session)
        self.assertEqual(dev2.bound, dev.bound)
        sess = self.coord.wait_peer('dev')
        # seq restarted: HELLO and PORTS are 1 and 2 on the new session
        self.assertEqual(sess._rx_seq, 2)
        self.assertEqual(dev2._tx_seq, 2)
        self.assertEqual(dev2.stats['rx'], 1)       # WELCOME only
        # nothing in flight was replayed to the new session
        time.sleep(0.1)
        self.assertEqual(calls, [Dev.SLOW_ADDR])
        self.assertEqual(dev2.stats['rx'], 1)
        # traffic flows both ways again; cpu's session never went down
        self.assertEqual(cpu.mmio_read('bus', 0x10, 4), 1)
        dev2.set_level('irq_out', 0, True)
        self.assertFalse(cpu.is_down)
        self.assertEqual(len(calls), 2)

    def test_reconnect_needs_new_token(self):
        self.coord.close()
        self.coord = base.link.Coordinator()
        compose(self.coord)
        c_end, p_end = base.link.socketpair()
        self.coord.attach(c_end, allow_none=False)
        token = self.coord.issue_token('cpu')
        cpu = base.link.PeerLink(p_end, 'cpu', Cpu().ports(),
                                 auth=('token', token))
        self.links.append(cpu)
        cpu.start(WAIT)
        cpu.close()
        self.assertTrue(wait_for(lambda: self.coord.session('cpu') is None))

        def again(auth=None):
            c_end, p_end = base.link.socketpair()
            self.coord.attach(c_end, allow_none=False)
            return cpu.reconnect(p_end, auth=auth)

        with self.assertRaises(base.link.Refused):
            again()
        new = again(('token', self.coord.issue_token('cpu')))
        self.links.append(new)
        self.assertFalse(new.is_down)


class BackpressureTest(unittest.TestCase):
    """The relay against slow and muted peers: bounded queues and relay
    table, no reader blocked on another session's socket."""

    def setUp(self):
        self.coord = None
        self.links = []
        self.raws = []

    def tearDown(self):
        if self.coord is not None:
            self.coord.close()
        for peer in self.links:
            peer.close()
        for raw in self.raws:
            raw.close()
        self.assertTrue(wait_for(lambda: not link_threads()),
                        f'threads left: {link_threads()}')

    def make_coord(self, **kwargs):
        # no heartbeat: a muted peer must hurt nobody even while it lives
        self.coord = base.link.Coordinator(heartbeat_ms=0, **kwargs)
        compose(self.coord)

    def start(self, peer_id, ports):
        c_end, p_end = base.link.socketpair()
        self.coord.attach(c_end)
        peer = base.link.PeerLink(p_end, peer_id, ports, heartbeat_ms=0)
        self.links.append(peer)
        return peer.start(WAIT)

    def muted_dev(self):
        pb = base.pb
        dev = _RawPeer(self.coord, 'dev',
                       [('regs', pb.PORT_MMIO, pb.DIR_IN),
                        ('uart', pb.PORT_UART, pb.DIR_INOUT)])
        self.raws.append(dev)
        return dev

    def test_muted_target(self):
        limit = 300 * 1024
        self.make_coord(max_queue_bytes=limit)
        dev = self.muted_dev()
        cpu = self.start('cpu', Cpu().ports())
        chunk = bytes(64 * 1024)
        start = time.monotonic()
        for _ in range(40):         # 2.5 MiB toward a peer that never reads
            cpu.stream_send('uart', chunk)
        # cpu's reader at the coordinator is not stuck on dev's socket
        # (with the U37 relay the ping never returned: test_muted_target
        # hung with the session queues disabled)
        self.assertLess(cpu.ping(deadline_ms=30000), SLOW)
        self.assertLess(time.monotonic() - start, 5 * SLOW)
        cpu_sess = self.coord.session('cpu')
        self.assertTrue(wait_for(lambda: cpu_sess.stats['dropped'] > 0))
        self.assertGreater(dev.sess.stats['backpressure'], 0)
        self.assertLessEqual(dev.sess.backlog, 2 * limit)
        # a request to the full target is refused at once
        with self.assertRaises(base.link.BusyError):
            cpu.mmio_read('bus', 0, 4)
        self.assertFalse(cpu.is_down)
        self.assertFalse(dev.sess.is_down)

    def test_relay_table_bound(self):
        self.make_coord(max_relay=4)
        dev = self.muted_dev()
        cpu = self.start('cpu', Cpu().ports())
        results = []
        # long enough that the four are still outstanding at the fifth
        # on a loaded machine
        deadline_ms = int(2 * SLOW * 1000)
        threads = [threading.Thread(target=lambda: results.append(capture(
            lambda: cpu.mmio_read('bus', 0, 4, deadline_ms=deadline_ms))))
            for _ in range(4)]
        for thread in threads:
            thread.start()
        self.assertTrue(wait_for(lambda: len(dev.sess.relay) == 4))
        with self.assertRaises(base.link.BusyError) as cm:
            cpu.mmio_read('bus', 0, 4, deadline_ms=deadline_ms)
        self.assertIn('outstanding', cm.exception.detail)
        for thread in threads:
            thread.join(4 * SLOW)
        self.assertEqual([type(r) for r in results],
                         [base.link.LinkTimeout] * 4)
        # the entries expire with their deadline (the session wakes)
        self.assertTrue(wait_for(lambda: not dev.sess.relay, SLOW))
        self.assertEqual(dev.sess.stats['expired'], 4)
        with self.assertRaises(base.link.LinkTimeout):
            cpu.mmio_read('bus', 0, 4, deadline_ms=100)

    def test_muted_requester(self):
        # answers relayed to a requester that does not read fill its
        # queue past the hard bound: that session goes DOWN, nobody waits
        limit = 300 * 1024
        self.make_coord(max_queue_bytes=limit)
        self.start('dev', Dev().ports())
        pb = base.pb
        cpu = _RawPeer(self.coord, 'cpu', [('dma', pb.PORT_MEM, pb.DIR_OUT)])
        self.raws.append(cpu)
        port = cpu.welcome.welcome.ports[0].id
        for corr in range(1, 9):    # 8 x 128 KiB answers
            env = base.wire.make(pb, 'MSG_MEM_READ_REQ', corr_id=corr,
                                 port=port, deadline_ms=5000)
            env.mem_read_req.len = base.link.MAX_MEM_CHUNK
            cpu.raw.send(env)
        self.assertTrue(cpu.sess.wait_down(WAIT))
        self.assertIn('send queue over', cpu.sess.down_reason)
        self.assertFalse(self.coord.session('dev').is_down)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--gendir', help='protoc --python_out directory')
    parser.add_argument('--protoc', help='protoc to generate the schema')
    args, rest = parser.parse_known_args()
    reason = base.setup(args.gendir, args.protoc)
    if reason:
        print(f'SKIP: {reason}', file=sys.stderr)
        sys.exit(base.SKIP)
    if OPENSSL is None:
        print('openssl not found: the TLS cases are skipped',
              file=sys.stderr)
    try:
        unittest.main(argv=[sys.argv[0]] + rest, verbosity=2)
    finally:
        if 'dir' in PKI:
            shutil.rmtree(PKI['dir'])


if __name__ == '__main__':
    main()
