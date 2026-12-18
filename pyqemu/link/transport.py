# SPDX-License-Identifier: GPL-2.0-or-later
"""
Link transports: reliable, ordered byte streams that carry frames.

A transport knows nothing of the protocol.  It offers:

- ``send(data)``: write all of ``data`` or raise `OSError`;
- ``read(n)``: block until exactly ``n`` bytes arrive and return them,
  or return fewer (possibly none) once the stream has ended;
- ``close()``: idempotent; wakes a reader blocked in ``read``.

One thread reads and any number of threads send (the endpoint
serializes sends).  `loopback` is the in-process pair, for direct
Python emulators and tests; `socketpair` is the coordinator-to-child
default (an fd of the pair can be passed to a child process, as the QMP
socketpair in pyqemu/process.py).

U38 adds the transports for peers the coordinator does not start:

- a Unix-domain socket (`UnixListener`, `unix_connect`): private, the
  socket file's mode (0600 by default) and its directory protect it;
- TCP with mutual TLS (`TlsListener`, `tls_connect`, built on the
  contexts of `tls_server_context` and `tls_client_context`): Python's
  stdlib ``ssl``, the coordinator's CA verifies both certificates.
  There is no plaintext TCP transport, and a listener refuses a context
  that does not require a client certificate.

A listener is handed to `Coordinator.listen`, which accepts in its own
thread.  Pipe/stdio transports are not implemented.

Waits for socket readiness use ``select.poll`` where the host has it
(any descriptor number); elsewhere ``select.select``, whose descriptor
limit (``FD_SETSIZE``) then applies.
"""

import math
import os
import select
import socket
import ssl
import struct
import threading
from typing import Optional, Set, Tuple

from .errors import LinkError, TlsError


# The TLS floor of both contexts.
TLS_MINIMUM = ssl.TLSVersion.TLSv1_2


def _wait_fd(fd: int, write: bool, timeout: Optional[float]) -> bool:
    """
    Wait until ``fd`` is readable (``write`` False) or writable, at most
    ``timeout`` seconds (None: no limit).

    :return: False after the timeout; True once ready, also for an
        error, a hangup or an invalid (closed) descriptor, which the
        caller's next call reports.

    Each call has its own poll object, so concurrent waits (a reader
    and a writer of one socket) do not share state.
    """
    if fd < 0:
        return True
    if hasattr(select, 'poll'):
        poller = select.poll()
        poller.register(fd, select.POLLOUT if write else select.POLLIN)
        msec = None if timeout is None else max(0, math.ceil(timeout * 1000))
        return bool(poller.poll(msec))
    # no poll (Windows): select, limited to FD_SETSIZE descriptors
    fds = [fd]
    ready = select.select([], fds, [], timeout) if write else \
        select.select(fds, [], [], timeout)
    return bool(ready[0] or ready[1])


def _check_timeout(name: str, value: object) -> None:
    """A timeout must be a finite number of seconds above zero."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or \
       not math.isfinite(value) or value <= 0:
        raise ValueError(f'{name} must be a positive number of seconds: '
                         f'{value!r}')


class Transport:
    """Interface of a link transport."""

    kind = 'abstract'
    # True if the transport is private to the two ends by construction
    # (no address anyone else can reach), so auth scheme "none" may be
    # accepted on it (section 11).
    private = False
    # The subject commonName of the peer's verified TLS certificate;
    # None on a transport without one.
    identity: Optional[str] = None

    def send(self, data: bytes) -> None:
        """Write all of ``data`` or raise `OSError`."""
        raise NotImplementedError

    def read(self, n: int) -> bytes:
        """Exactly ``n`` bytes, or fewer once the stream has ended."""
        raise NotImplementedError

    def close(self) -> None:
        """Close both directions; idempotent; wakes the reader."""
        raise NotImplementedError


class _Pipe:  # pylint: disable=too-few-public-methods
    """One direction of a loopback pair: an unbounded byte buffer."""

    def __init__(self) -> None:
        self.cond = threading.Condition()
        self.buf = bytearray()
        self.closed = False


class LoopbackTransport(Transport):
    """One end of an in-process byte-stream pair."""

    kind = 'loopback'
    private = True

    def __init__(self, rx: _Pipe, tx: _Pipe):
        self._rx = rx
        self._tx = tx

    def send(self, data: bytes) -> None:
        with self._tx.cond:
            if self._tx.closed:
                raise BrokenPipeError('loopback closed')
            self._tx.buf += data
            self._tx.cond.notify_all()

    def read(self, n: int) -> bytes:
        with self._rx.cond:
            while len(self._rx.buf) < n and not self._rx.closed:
                self._rx.cond.wait()
            out = bytes(self._rx.buf[:n])
            del self._rx.buf[:n]
            return out

    def close(self) -> None:
        # Closing either end ends both directions, as for a socket pair
        # whose one end is closed.  Bytes already sent stay readable.
        for pipe in (self._rx, self._tx):
            with pipe.cond:
                pipe.closed = True
                pipe.cond.notify_all()


def loopback() -> Tuple[LoopbackTransport, LoopbackTransport]:
    """A connected in-process transport pair."""
    a_to_b, b_to_a = _Pipe(), _Pipe()
    return LoopbackTransport(b_to_a, a_to_b), LoopbackTransport(a_to_b, b_to_a)


class SocketTransport(Transport):
    """A transport over a connected stream socket; owns the socket."""

    kind = 'socket'

    def __init__(self, sock: socket.socket, private: bool = False):
        self._sock = sock
        self._lock = threading.Lock()
        self._closed = False
        self.private = private

    def fileno(self) -> int:
        """The socket's file descriptor."""
        return self._sock.fileno()

    def send(self, data: bytes) -> None:
        self._sock.sendall(data)

    def read(self, n: int) -> bytes:
        chunks = []
        got = 0
        while got < n:
            try:
                chunk = self._sock.recv(min(n - got, 65536))
            except OSError:
                if self._closed:
                    break
                raise
            if not chunk:
                break
            chunks.append(chunk)
            got += len(chunk)
        return b''.join(chunks)

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
        try:
            # shutdown wakes a reader blocked in recv on this socket.
            self._sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._sock.close()


def socketpair() -> Tuple[SocketTransport, SocketTransport]:
    """A connected socketpair transport pair (AF_UNIX where available)."""
    a, b = socket.socketpair()
    return SocketTransport(a, private=True), SocketTransport(b, private=True)


# -- listeners ---------------------------------------------------------------


class Listener:
    """
    A listening socket that yields transports.

    `accept` blocks for one connection and returns its transport (after
    the TLS handshake for `TlsListener`).  `Coordinator.listen` uses the
    split ``_accept_raw``/``_wrap`` so that a slow handshake does not
    hold the accept loop.
    """

    kind = 'abstract'

    def __init__(self, sock: socket.socket):
        self._sock = sock
        self._lock = threading.Lock()
        self._closed = False

    @property
    def closed(self) -> bool:
        """True once `close` ran."""
        return self._closed

    def _accept_raw(self, timeout: Optional[float]) -> Optional[socket.socket]:
        """One connected socket, or None after ``timeout`` or close."""
        try:
            ready = _wait_fd(self._sock.fileno(), False, timeout)
        except (OSError, ValueError):
            if self._closed:
                return None
            raise
        if self._closed or not ready:
            return None
        try:
            conn, _ = self._sock.accept()
        except OSError:
            if self._closed:
                return None
            raise
        try:
            conn.setblocking(True)
        except BaseException:
            conn.close()
            raise
        return conn

    def _wrap(self, conn: socket.socket) -> Transport:
        raise NotImplementedError

    def accept(self, timeout: Optional[float] = None) -> Optional[Transport]:
        """
        Accept one connection.

        :return: its transport, or None after ``timeout`` seconds.
        :raise LinkError: the connection was rejected (`TlsError` for a
            failed TLS handshake); it is closed.
        :raise OSError: the connection failed before or outside TLS (a
            reset, the handshake timeout, the listener closed); it is
            closed.
        """
        conn = self._accept_raw(timeout)
        return None if conn is None else self._wrap(conn)

    def close(self) -> None:
        """Stop listening; idempotent."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
        self._sock.close()


class UnixListener(Listener):
    """
    A Unix-domain stream socket at ``path``.

    The socket file gets ``mode``.  Privacy, and so auth scheme
    ``none``, depends on it (`private`):

    - owner-only ``mode`` (nothing for group or others; the default
      0600) on a host with ``SO_PEERCRED``: every connection's peer uid
      is checked and one from another uid is rejected at accept (this
      also closes the window between bind and chmod); the transports
      are private;
    - any other ``mode``, or a host without ``SO_PEERCRED``: no uid
      check, the transports are not private, so a peer must
      authenticate with a token (``none`` is refused).

    An existing file at ``path`` is an error (`OSError`), not replaced.
    `close` removes the file.
    """

    kind = 'unix'

    def __init__(self, path: str, mode: int = 0o600, backlog: int = 16):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.bind(path)
            try:
                os.chmod(path, mode)
                self._ino = os.stat(path).st_ino
                sock.listen(backlog)
            except BaseException:
                os.unlink(path)
                raise
        except BaseException:
            sock.close()
            raise
        super().__init__(sock)
        self.path = path
        self.private = not mode & 0o077 and hasattr(socket, 'SO_PEERCRED')
        self._uid = os.getuid()

    def _wrap(self, conn: socket.socket) -> SocketTransport:
        try:
            if self.private:
                self._check_peer(conn)
            return SocketTransport(conn, private=self.private)
        except BaseException:
            conn.close()
            raise

    def _check_peer(self, conn: socket.socket) -> None:
        fmt = 'iII'     # struct ucred: pid_t pid, uid_t uid, gid_t gid
        try:
            _, uid, _ = struct.unpack(fmt, conn.getsockopt(
                socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize(fmt)))
        except (OSError, struct.error) as exc:
            raise LinkError(f'{self.path}: no peer credentials: '
                            f'{exc}') from exc
        if uid != self._uid:
            raise LinkError(f'{self.path}: connection from uid {uid}')

    def close(self) -> None:
        with self._lock:
            closed = self._closed
        super().close()
        if closed:
            return
        try:
            if os.stat(self.path).st_ino == self._ino:
                os.unlink(self.path)
        except OSError:
            pass


def unix_connect(path: str, timeout: float = 5.0) -> SocketTransport:
    """Connect to a `UnixListener`.  The peer's end is marked
    private; what the coordinator accepts is its listener's business."""
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(timeout)
        sock.connect(path)
        sock.settimeout(None)
    except BaseException:
        sock.close()
        raise
    return SocketTransport(sock, private=True)


# -- TCP with mutual TLS -----------------------------------------------------


def tls_server_context(certfile: str, keyfile: str,
                       cafile: str) -> ssl.SSLContext:
    """
    The coordinator's context: its server certificate and key, and the
    CA that must have signed every peer's client certificate (required).
    """
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = TLS_MINIMUM
    ctx.load_cert_chain(certfile, keyfile)
    ctx.load_verify_locations(cafile)
    ctx.verify_mode = ssl.CERT_REQUIRED
    return ctx


def _check_context(context: object, server: bool) -> None:
    """
    Refuse a context weaker than `tls_server_context` (``server``) or
    `tls_client_context` builds: the other side's protocol, no
    certificate required, a server that checks host names or a client
    that does not, or a TLS floor below `TLS_MINIMUM`.
    """
    if server:
        what = 'the listener context must be a PROTOCOL_TLS_SERVER ' \
            'context that requires a client certificate'
        protocol = ssl.PROTOCOL_TLS_SERVER
    else:
        what = 'the context must be a PROTOCOL_TLS_CLIENT context that ' \
            'verifies the coordinator certificate and its name'
        protocol = ssl.PROTOCOL_TLS_CLIENT
    if not isinstance(context, ssl.SSLContext) or \
       context.protocol != protocol or \
       context.verify_mode != ssl.CERT_REQUIRED or \
       context.check_hostname != (not server):
        raise ValueError(what)
    # MINIMUM_SUPPORTED (-2), the stdlib default, is below the floor
    if int(context.minimum_version) < int(TLS_MINIMUM):
        raise ValueError(f'the context allows {context.minimum_version!r}; '
                         f'the minimum is {TLS_MINIMUM!r}')


def tls_client_context(cafile: str, certfile: str,
                       keyfile: str) -> ssl.SSLContext:
    """
    A peer's context: the CA that signed the coordinator's server
    certificate (whose name is checked) and the peer's own client
    certificate and key.
    """
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = TLS_MINIMUM
    ctx.load_verify_locations(cafile)
    ctx.load_cert_chain(certfile, keyfile)
    return ctx


def _common_name(cert: Optional[dict]) -> Optional[str]:
    """The subject commonName of a verified certificate; None unless
    there is exactly one."""
    names = [value for rdn in (cert or {}).get('subject', ())
             for key, value in rdn if key == 'commonName']
    return names[0] if len(names) == 1 else None


class TlsTransport(Transport):
    """
    A transport over a TLS socket; owns it.

    An ``ssl`` socket must not be read and written by two threads at
    once, so the socket is non-blocking, every TLS call runs under one
    lock, and the waits for readiness happen outside it.
    """

    kind = 'tls'
    _POLL = 0.1     # seconds between checks for close while waiting

    def __init__(self, sock: ssl.SSLSocket):
        sock.setblocking(False)
        self._sock = sock
        self._io = threading.Lock()
        self._closed = False
        self.identity = _common_name(sock.getpeercert())

    def _wait(self, write: bool) -> None:
        # bounded, so that a close in another thread is seen even if it
        # does not wake the wait (close also shuts the socket down)
        if self._closed:
            return
        try:
            _wait_fd(self._sock.fileno(), write, self._POLL)
        except (OSError, ValueError):
            pass    # closed under us; the next call sees _closed

    def send(self, data: bytes) -> None:
        view = memoryview(data)
        while view:
            want_write = True
            with self._io:
                if self._closed:
                    raise BrokenPipeError('TLS transport closed')
                try:
                    view = view[self._sock.send(view[:16384]):]
                    continue
                except ssl.SSLWantReadError:
                    want_write = False
                except ssl.SSLWantWriteError:
                    pass
                except BlockingIOError:
                    pass
            self._wait(want_write)

    def read(self, n: int) -> bytes:
        out = bytearray()
        while len(out) < n:
            want_write = False
            with self._io:
                if self._closed:
                    break
                try:
                    chunk = self._sock.recv(min(n - len(out), 65536))
                except ssl.SSLWantReadError:
                    chunk = None
                except ssl.SSLWantWriteError:
                    chunk, want_write = None, True
                except BlockingIOError:
                    chunk = None
                except OSError:
                    if self._closed:
                        break
                    raise
            if chunk is None:
                self._wait(want_write)
                continue
            if not chunk:
                break
            out += chunk
        return bytes(out)

    def close(self) -> None:
        with self._io:
            if self._closed:
                return
            self._closed = True
            # No close_notify: it could block on a peer that does not
            # read.  The peer sees the end of the stream.
            try:
                self._sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            self._sock.close()


class TlsListener(Listener):
    """
    A TCP listener at ``(host, port)`` that requires mutual TLS.

    ``context`` must be a server context that requires a client
    certificate with TLS 1.2 or later (`ValueError` otherwise, as for a
    non-positive ``handshake_timeout``; `tls_server_context` builds
    one): unauthenticated TCP is never accepted.  The handshake must
    complete in ``handshake_timeout`` seconds; `close` aborts the
    handshakes in progress.  A failed TLS handshake (``ssl.SSLError``)
    raises `TlsError`; a connection that fails otherwise (a reset, the
    timeout, the listener closed) raises its `OSError`.  ``port`` 0
    picks a free port; the bound address is `address`.  Bind a specific
    address the peers dial rather than a wildcard unless every interface
    is meant to be reachable.
    """

    kind = 'tls'

    def __init__(self, host: str, port: int, context: ssl.SSLContext,
                 handshake_timeout: float = 10.0, backlog: int = 16):
        _check_context(context, server=True)
        _check_timeout('handshake_timeout', handshake_timeout)
        sock = socket.create_server((host, port), backlog=backlog)
        super().__init__(sock)
        self.address: Tuple[str, int] = sock.getsockname()[:2]
        self._context = context
        self._timeout = handshake_timeout
        self._inflight: Set[ssl.SSLSocket] = set()

    def _wrap(self, conn: socket.socket) -> TlsTransport:
        tls = None
        try:
            conn.settimeout(self._timeout)
            # the SSL socket takes over conn's descriptor here, so close
            # can abort the handshake through it
            tls = self._context.wrap_socket(conn, server_side=True,
                                            do_handshake_on_connect=False)
            with self._lock:
                if self._closed:
                    raise OSError('listener closed')
                self._inflight.add(tls)
            try:
                tls.do_handshake()
            finally:
                with self._lock:
                    self._inflight.discard(tls)
            return TlsTransport(tls)
        except ssl.SSLError as exc:
            (tls or conn).close()
            if self._closed:    # aborted by close, not a TLS failure
                raise OSError(f'listener closed: {exc}') from exc
            raise TlsError(f'TLS handshake: {exc}') from exc
        except BaseException:
            (tls or conn).close()
            raise

    def close(self) -> None:
        super().close()
        with self._lock:
            inflight = list(self._inflight)
        for tls in inflight:
            # the plain socket shutdown: SSLSocket.shutdown would drop
            # its SSL object under the thread still in do_handshake
            try:
                socket.socket.shutdown(tls, socket.SHUT_RDWR)
            except OSError:
                pass


def tls_connect(host: str, port: int, context: ssl.SSLContext,
                server_hostname: Optional[str] = None,
                timeout: float = 5.0) -> TlsTransport:
    """
    Connect to a `TlsListener`.

    ``context`` must be a client context that verifies the server
    certificate and its name with TLS 1.2 or later (`ValueError`
    otherwise, as for a non-positive ``timeout``; `tls_client_context`
    builds one); the name is ``server_hostname``, by default ``host``.

    :raise TlsError: the TLS handshake failed: a certificate check, a
        TLS alert, or no handshake within ``timeout`` seconds.
    :raise OSError: the TCP connection itself failed (refused,
        unreachable, connect timeout).
    """
    _check_context(context, server=False)
    _check_timeout('timeout', timeout)
    sock = socket.create_connection((host, port), timeout)
    tls = None
    try:
        try:
            tls = context.wrap_socket(sock,
                                      server_hostname=server_hostname or host)
        except OSError as exc:  # ssl.SSLError, or the handshake timeout
            raise TlsError(f'TLS handshake: {exc}') from exc
        return TlsTransport(tls)
    except BaseException:
        (tls or sock).close()
        raise
