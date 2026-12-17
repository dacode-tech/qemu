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
socketpair in pyqemu/process.py).  Unix-socket, TCP/TLS and pipe/stdio
transports are later work (U38).
"""

import socket
import threading
from typing import Tuple


class Transport:
    """Interface of a link transport."""

    kind = 'abstract'
    # True if the transport is private to the two ends by construction
    # (no address anyone else can reach), so auth scheme "none" may be
    # accepted on it (section 11).
    private = False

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
