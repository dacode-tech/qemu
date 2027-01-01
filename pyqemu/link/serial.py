# SPDX-License-Identifier: GPL-2.0-or-later
"""
A stock socket chardev on a ``uart`` link port (U508, D95 C4 L-B): the
stock-chardev adapter of section 8 of
.agents/knowledge/patterns/interconnect-protocol.md.

`ChardevUartBridge` connects, as the client, to the listening socket of
one child's stock chardev (``-chardev socket,server=on``, the
``socket`` kind of ``Machine.add_chardev``; a Unix socket path, or TCP
on loopback only) and speaks D6 to the coordinator as a
``PEER_FOREIGN`` peer with one port: ``uart``, kind ``uart``
(``PORT_UART``, capability ``port.stream``), direction ``inout``.
Bytes read from the chardev leave as STREAM_DATA events; STREAM_DATA
received from the link is written into the chardev.  The byte stream
has no framing and no response.  The two bridges of a UART link are
joined with ``Coordinator.connect('m0-uart', 'uart', 'dk2-uart7',
'uart')``::

    coord.connect('m0-uart', 'uart', 'dk2-uart7', 'uart')
    c_end, b_end = socketpair()
    coord.attach(c_end)
    m0 = ChardevUartBridge(b_end, 'm0-uart', '/run/dir/m0-uart.sock')
    m0.start()
    ...
    m0.close()          # before the child closes

Peer ids: a bridge is its own peer, beside the child it serves.  A child
attached with ``link=`` already holds its own peer id (``m0``,
``dk2``); a bridge with the same id is refused (REFUSE ``ERR_BUSY``),
so the caller picks a distinct bridge id, ``<child>-<uart>`` by
convention.

Time: advisory only, as the E3 netdev (D55).  A stock chardev has no
virtual clock, so the bridge has no virtual time: it never offers
``time.lockstep`` and stamps its frames 0, the protocol's unclocked
sender.  A receiving peer therefore does not time its bytes, and the
lateness counters of its own CLOCK stay 0; they are not meaningful
and the bridge does not report them.  A coordinator in performance mode
gets no pace point from it.  (Both are the existing rules for a
``vtime_ns`` of 0: ``PeerLink._advisory_event`` in peer.py times no
lateness for it, and ``_TimeMaster._observe`` in coordinator.py takes
no pace point from a CLOCK stamped 0.)

Flow and loss (cortex-m0-uart-link.md section 5): back-pressure works
hop by hop only.  From the chardev the bridge reads only as fast as it
can send on the link (the chardev's own FIFO back-pressures the guest
UART).  Towards the chardev it keeps a write buffer bounded at
``buffer_bytes`` (64 KiB) and writes no faster than the socket accepts;
bytes that do not fit are dropped and counted (``dropped_overflow``),
the link's reader thread never blocks and the session stays UP, so the
other direction keeps flowing.  D6 has no credit scheme: the sending
bridge cannot see the far buffer, and the coordinator's own drops past
``max_queue_bytes`` are in its sessions' ``stats['dropped']`` (source)
and ``stats['backpressure']`` (target).

Counters (`counters`, a consistent snapshot; all bytes unless noted):

=====================  ===============================================
``from_chardev``       read from the chardev socket
``to_link``            of those, sent on the link as STREAM_DATA
``to_link_events``     STREAM_DATA events sent (count)
``unsent``             read from the chardev but not sent: the port
                       not bound, or the session DOWN
``from_link``          STREAM_DATA payload received from the link
``from_link_events``   STREAM_DATA events received (count)
``to_chardev``         written to the chardev socket
``dropped_overflow``   received from the link, dropped at the full
                       write buffer
``overflow_events``    received events that lost bytes that way (count)
``dropped_closed``     received from the link but never written: left
                       in the buffer at the stop, or received after it
``buffered``           waiting in the write buffer now
``buffered_max``       the buffer's high-water mark
``partner_resets``     D57 RESET notices for the port (count)
=====================  ===============================================

so that ``from_link == to_chardev + dropped_overflow + dropped_closed +
buffered`` and ``from_chardev == to_link + unsent``, at any snapshot.

Failure and teardown (interconnect-protocol.md section 10): a chardev
EOF or socket error ends the bridge: it sends BYE, the coordinator
detaches it and sends the partner bridge's port the D57 RESET
(``partner <id>/uart down: ...``), and the run continues.  A link DOWN
(BYE from the coordinator, heartbeat, transport) ends it too and
disconnects the chardev client, which the stock server then accepts
again.  A bridge is one session: a reconnect is a new
`ChardevUartBridge` (new HELLO, nothing replayed).  The owner calls
`close` or `bye` before closing the children; neither leaves a thread
or a socket behind.  A received partner RESET is counted and its
reason kept (`last_reset`); the buffer is not flushed (bytes already
on a UART wire are not recalled).

Threads: the `PeerLink`'s, plus ``link-<peer id>-chardev-rx`` (reads
the chardev, sends on the link) and ``link-<peer id>-chardev-tx``
(drains the write buffer).  Both wait in ``poll`` on the socket and a
stop pipe, never busy-wait, and are joined by `close`.  Security: the
chardev socket is unauthenticated; keep it in an owner-only directory
or on loopback, with the bridge on the child's host (only the D6 hop may
cross hosts).

The spelling is provisional (D95 C9) and not re-exported from
`pyqemu.link`.
"""

import ipaddress
import logging
import os
import select
import socket
import threading
from typing import Any, Dict, List, Optional, Tuple, Union

from . import wire
from .errors import LinkDown, UnknownPortError
from .peer import PeerLink, Port
from .transport import Transport


LOG = logging.getLogger(__name__)

# What the bridge serves: a byte stream, never time.lockstep.
UART_CAPS: Dict[str, int] = {'port.stream': 1}
DEFAULT_PORT = 'uart'
DEFAULT_BUFFER_BYTES = 64 * 1024
DEFAULT_READ_BYTES = 4096
# a closed reader is an EPIPE error, never a SIGPIPE
_SEND_FLAGS = getattr(socket, 'MSG_NOSIGNAL', 0)

COUNTERS = ('from_chardev', 'to_link', 'to_link_events', 'unsent',
            'from_link', 'from_link_events', 'to_chardev',
            'dropped_overflow', 'overflow_events', 'dropped_closed',
            'buffered', 'buffered_max', 'partner_resets')

Chardev = Union[str, Tuple[str, int], socket.socket]


def _positive(name: str, value: Any, limit: Optional[int] = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0 \
       or (limit is not None and value > limit):
        raise ValueError(f'{name} {value!r}')
    return value


def _resolve_loopback(host: str, port: int) -> List[Tuple[int, Any]]:
    """
    The ``(family, sockaddr)`` pairs of ``host``:``port``, resolved once;
    `ValueError` unless every one is a loopback address (the chardev
    socket is unauthenticated).  `start` connects to exactly these, so
    no later resolution can point the bridge elsewhere.
    """
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ValueError(f'chardev host {host!r}: {exc}') from exc
    addrs = [(info[0], info[4]) for info in infos
             if info[0] in (socket.AF_INET, socket.AF_INET6)]
    if not addrs or not all(
            ipaddress.ip_address(sa[0].split('%')[0]).is_loopback
            for _, sa in addrs):
        raise ValueError(f'chardev host {host!r} is not loopback: a TCP '
                         f'chardev is unauthenticated')
    return addrs


class ChardevUartBridge:
    """
    One stock chardev's session with the coordinator (module docstring).

    :param transport: the bridge's end of a link transport.
    :param peer_id: the bridge's peer name; distinct from the child's
        own peer id.
    :param chardev: the chardev's listening socket: a Unix socket path
        (str), a ``(host, port)`` TCP address on loopback, or a
        connected stream socket (the bridge takes it over).  Connected
        by `start`.
    :param port: the name of the link port (default ``uart``).
    :param buffer_bytes: the bound of the write buffer towards the
        chardev (default 64 KiB).
    :param read_bytes: the most bytes per read from the chardev, hence
        per STREAM_DATA event (at most `wire.MAX_STREAM_CHUNK`).
    :param auth, pb, heartbeat_ms, heartbeat_misses: as `PeerLink`.

    ``link`` is the `PeerLink` (its ``stats`` hold the session
    counters).
    """

    # pylint: disable=too-many-instance-attributes

    def __init__(self, transport: Transport, peer_id: str, chardev: Chardev,
                 *, port: str = DEFAULT_PORT,
                 buffer_bytes: int = DEFAULT_BUFFER_BYTES,
                 read_bytes: int = DEFAULT_READ_BYTES,
                 auth: Tuple[str, bytes] = ('none', b''), pb: Any = None,
                 heartbeat_ms: int = 1000, heartbeat_misses: int = 3):
        # pylint: disable=too-many-arguments
        self._addrs: List[Tuple[int, Any]] = []
        if isinstance(chardev, socket.socket):
            if chardev.type != socket.SOCK_STREAM:
                raise ValueError('the chardev socket is not a stream socket')
        elif isinstance(chardev, tuple):
            if len(chardev) != 2 or not isinstance(chardev[0], str) or \
               isinstance(chardev[1], bool) or \
               not isinstance(chardev[1], int) or \
               not 0 < chardev[1] < 65536:
                raise ValueError(f'chardev address {chardev!r}')
            self._addrs = _resolve_loopback(*chardev)
        elif not isinstance(chardev, str) or not chardev:
            raise TypeError(f'chardev {chardev!r}: a Unix socket path, a '
                            f'(host, port) pair or a socket')
        self.chardev = chardev
        self.port = port
        self.buffer_bytes = _positive('buffer_bytes', buffer_bytes)
        self.read_bytes = _positive('read_bytes', read_bytes,
                                    wire.MAX_STREAM_CHUNK)
        # _lock guards the socket, the buffer, the counters and the stop
        # state; held only across non-blocking socket calls
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._out = bytearray()
        self._c: Dict[str, int] = dict.fromkeys(COUNTERS, 0)
        self._sock: Optional[socket.socket] = None
        self._wake_r: Optional[int] = None
        self._wake_w: Optional[int] = None
        self._stop: Optional[str] = None
        self._alive = 0
        self._threads: List[threading.Thread] = []
        self._started = False
        self.last_reset: Optional[str] = None
        self.link = PeerLink(
            transport, peer_id,
            [Port(port, 'uart', 'inout', event=self._from_link,
                  reset=self._partner_reset)],
            kind='foreign', auth=auth, caps=dict(UART_CAPS), pb=pb,
            clock=lambda: 0, heartbeat_ms=heartbeat_ms,
            heartbeat_misses=heartbeat_misses, on_down=self._link_down)

    def __repr__(self) -> str:
        state = 'down' if self.link.is_down else \
            'up' if self._started else 'new'
        return f'<ChardevUartBridge {self.peer_id} {state}>'

    # -- session ----------------------------------------------------------

    @property
    def peer_id(self) -> str:
        """The bridge's name in the composition."""
        return self.link.peer_id

    @property
    def bound(self) -> Dict[str, int]:
        """Port name -> bound id, once WELCOMEd."""
        return self.link.bound

    @property
    def is_down(self) -> bool:
        """True once the session is DOWN."""
        return self.link.is_down

    @property
    def down_reason(self) -> Optional[str]:
        """Why the session went DOWN, or None."""
        return self.link.down_reason

    @property
    def stop_reason(self) -> Optional[str]:
        """
        Why the bridge stopped, or None while it runs; the first cause
        wins:

        - ``chardev EOF``, ``chardev read error: ...``, ``chardev write
          error: ...``: the chardev side ended (the bridge sent BYE);
        - ``link down: <session reason>``: the session ended first (a
          BYE from the coordinator, the heartbeat, the transport);
        - ``bye: <reason>``: the owner's `bye`;
        - the owner's `close` reason;
        - ``start failed: <error>``: `start` raised.

        `down_reason` is the session's own view, which after the
        bridge's BYE may be the coordinator closing the transport.
        """
        with self._lock:
            return self._stop

    @property
    def dropped_overflow(self) -> int:
        """Bytes from the link dropped at the full write buffer."""
        with self._lock:
            return self._c['dropped_overflow']

    def counters(self) -> Dict[str, int]:
        """A consistent snapshot of the byte counters (module
        docstring)."""
        with self._lock:
            return dict(self._c)

    def start(self, timeout: float = 5.0) -> 'ChardevUartBridge':
        """
        Connect to the chardev, then run the handshake; the chardev
        threads start once WELCOMEd.  Once only, and not after `close`.
        On any failure nothing is left: no chardev connection, no
        thread, the session closed.

        :raise OSError: the chardev does not accept the connection.
        :raise LinkDown: `close` ran during `start`.
        :raise: as `PeerLink.start` (Refused, LinkTimeout, ...).
        """
        with self._lock:
            if self._started:
                raise RuntimeError(f'{self.peer_id}: already started')
            if self._stop is not None:
                raise LinkDown(f'{self.peer_id}: closed: {self._stop}')
            self._started = True
        try:
            self._start(timeout)
        except BaseException as exc:
            self._set_stop(f'start failed: {exc!r}')
            self.link.close(f'start failed: {exc!r}')
            self._release()
            raise
        if self.stop_reason is not None:
            # DOWN right after WELCOME: no chardev thread owns the
            # connection, so it goes now
            self._release()
        return self

    def _start(self, timeout: float) -> None:
        sock = self._connect(timeout)
        try:
            sock.setblocking(False)
            wake_r, wake_w = os.pipe()
        except BaseException:
            sock.close()
            raise
        with self._lock:
            # from here `_release` owns the socket and the pipe
            self._sock, self._wake_r, self._wake_w = sock, wake_r, wake_w
            if self._stop is not None:
                raise LinkDown(f'{self.peer_id}: closed: {self._stop}')
        self.link.start(timeout)
        failed: Optional[BaseException] = None
        with self._lock:
            # under _lock: a concurrent `close` either stopped the bridge
            # before (no thread starts) or sees every started thread
            if self._stop is not None:      # DOWN right after WELCOME
                return
            for target, name in ((self._rx, 'rx'), (self._tx, 'tx')):
                thread = threading.Thread(
                    target=target, daemon=True,
                    name=f'link-{self.peer_id}-chardev-{name}')
                try:
                    thread.start()
                except BaseException as exc:  # pylint: disable=broad-except
                    failed = exc
                    break
                self._threads.append(thread)
                self._alive += 1
        if failed is not None:
            raise failed

    def wait_down(self, timeout: Optional[float] = None) -> bool:
        """Wait until the session is DOWN; True if it is."""
        return self.link.wait_down(timeout)

    def bye(self, reason: str = '') -> None:
        """Send BYE (when up), then `close`; `stop_reason` is
        ``bye: <reason>``."""
        self._set_stop(f'bye: {reason}')
        if self._started and not self.link.is_down:
            try:
                self.link.bye(reason)
            except LinkDown:
                pass
        self.close(f'bye: {reason}')

    def close(self, reason: str = 'closed') -> None:
        """Take the session DOWN (no BYE), disconnect the chardev and
        join the bridge's threads.  Idempotent.  Before `start`, a
        chardev socket handed to the constructor is closed as well."""
        self._set_stop(reason)
        own = None
        with self._lock:
            if not self._started and isinstance(self.chardev,
                                                socket.socket):
                own, self.chardev = self.chardev, '<socket>'
            threads = list(self._threads)
        if own is not None:
            own.close()
        self.link.close(reason)
        for thread in threads:
            if thread is not threading.current_thread():
                thread.join(5)
        self._release()

    # -- stopping ---------------------------------------------------------

    def _set_stop(self, reason: str) -> bool:
        """Stop the chardev side (any thread): wake both threads, end the
        chardev connection, count what the buffer still holds.  True the
        first time."""
        with self._lock:
            if self._stop is not None:
                return False
            self._stop = reason
            self._c['dropped_closed'] += len(self._out)
            self._out.clear()
            self._c['buffered'] = 0
            self._cond.notify_all()
            if self._wake_w is not None:
                try:
                    os.write(self._wake_w, b'x')
                except OSError:
                    pass
            if self._sock is not None:
                try:
                    self._sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
        LOG.debug('%s: chardev side stopped: %s', self.peer_id, reason)
        return True

    def _release(self) -> None:
        """Close the socket and the pipe once no chardev thread runs."""
        with self._lock:
            if self._alive:
                return
            sock, self._sock = self._sock, None
            fds = (self._wake_r, self._wake_w)
            self._wake_r = self._wake_w = None
        if sock is not None:
            sock.close()
        for fd in fds:
            if fd is not None:
                os.close(fd)

    def _thread_exit(self) -> None:
        with self._lock:
            self._alive -= 1
        self._release()

    def _link_down(self, reason: str) -> None:
        """The PeerLink's DOWN hook (the thread that saw it)."""
        self._set_stop(f'link down: {reason}')

    def _chardev_down(self, reason: str) -> None:
        """A chardev EOF or error (a chardev thread): BYE, so the
        coordinator detaches the bridge and resets its partner now."""
        reason = f'chardev {reason}'
        if not self._set_stop(reason):
            return
        LOG.info('%s: %s', self.peer_id, reason)
        try:
            self.link.bye(reason)
        except LinkDown:
            pass

    # -- connection -------------------------------------------------------

    def _connect(self, timeout: float) -> socket.socket:
        chardev = self.chardev
        if isinstance(chardev, socket.socket):
            with self._lock:
                self.chardev = '<socket>'
            return chardev
        if isinstance(chardev, tuple):
            return self._connect_tcp(timeout)
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.settimeout(timeout)
            sock.connect(chardev)
        except BaseException:
            sock.close()
            raise
        return sock

    def _connect_tcp(self, timeout: float) -> socket.socket:
        """Connect to the loopback addresses resolved and checked by the
        constructor, in order; the last error if none accepts."""
        error: Optional[OSError] = None
        for family, sockaddr in self._addrs:
            sock = socket.socket(family, socket.SOCK_STREAM)
            try:
                sock.settimeout(timeout)
                sock.connect(sockaddr)
            except OSError as exc:
                sock.close()
                error = exc
                continue
            except BaseException:
                sock.close()
                raise
            try:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass
            return sock
        assert error is not None
        raise error

    @staticmethod
    def _poll(sock: socket.socket, wake: int, event: int) -> Tuple[int, bool]:
        """Block until the socket has ``event`` (or an error) or the stop
        pipe is readable: (socket events, stop)."""
        poller = select.poll()
        poller.register(sock.fileno(), event)
        poller.register(wake, select.POLLIN)
        mask = 0
        stop = False
        for fd, ev in poller.poll():
            if fd == wake:
                stop = True
            else:
                mask = ev
        return mask, stop

    # -- chardev -> link --------------------------------------------------

    def _rx(self) -> None:
        try:
            with self._lock:
                sock, wake = self._sock, self._wake_r
            assert sock is not None and wake is not None
            while True:
                _, stop = self._poll(sock, wake, select.POLLIN)
                if stop:
                    return
                try:
                    data = sock.recv(self.read_bytes)
                except (BlockingIOError, InterruptedError):
                    continue
                except OSError as exc:
                    self._chardev_down(f'read error: {exc}')
                    return
                if not data:
                    self._chardev_down('EOF')
                    return
                self._send(data)
        except Exception:  # pylint: disable=broad-except
            LOG.exception('%s: chardev reader failed', self.peer_id)
            self._chardev_down('reader failed')
        finally:
            self._thread_exit()

    def _send(self, data: bytes) -> None:
        sent = False
        if self.port in self.link.bound and not self.link.is_down:
            try:
                self.link.stream_send(self.port, data)
                sent = True
            except (LinkDown, UnknownPortError):
                pass
        with self._lock:
            self._c['from_chardev'] += len(data)
            if sent:
                self._c['to_link'] += len(data)
                self._c['to_link_events'] += 1
            else:
                self._c['unsent'] += len(data)

    # -- link -> chardev --------------------------------------------------

    def _from_link(self, data: bytes, vtime_ns: int) -> None:
        """The port's STREAM_DATA handler (the link's reader thread):
        write what the socket takes now, buffer the rest up to the
        bound, drop and count the excess.  Never blocks."""
        # pylint: disable=unused-argument
        warn = False
        with self._lock:
            c = self._c
            c['from_link'] += len(data)
            c['from_link_events'] += 1
            if self._stop is not None or self._sock is None:
                c['dropped_closed'] += len(data)
                return None
            done = 0
            if not self._out:
                try:
                    done = self._sock.send(data, _SEND_FLAGS)
                except (BlockingIOError, InterruptedError):
                    pass
                except OSError:
                    pass    # the writer thread meets it and stops
                c['to_chardev'] += done
            rest = len(data) - done
            take = min(rest, self.buffer_bytes - len(self._out))
            if take > 0:
                self._out += data[done:done + take]
                self._cond.notify()
            lost = rest - take
            if lost:
                warn = c['dropped_overflow'] == 0
                c['dropped_overflow'] += lost
                c['overflow_events'] += 1
            c['buffered'] = len(self._out)
            c['buffered_max'] = max(c['buffered_max'], c['buffered'])
        if warn:
            LOG.warning('%s: the chardev does not keep up: write buffer of '
                        '%d bytes full, dropping (counted in '
                        'dropped_overflow)', self.peer_id, self.buffer_bytes)
        return None     # unclocked: timed against the clock (0), never late

    def _tx(self) -> None:
        try:
            with self._lock:
                sock, wake = self._sock, self._wake_r
            assert sock is not None and wake is not None
            while True:
                with self._cond:
                    while not self._out and self._stop is None:
                        self._cond.wait()
                    if self._stop is not None:
                        return
                _, stop = self._poll(sock, wake, select.POLLOUT)
                if stop:
                    return
                error = None
                with self._lock:
                    if not self._out or self._stop is not None:
                        continue
                    try:
                        done = sock.send(self._out, _SEND_FLAGS)
                    except (BlockingIOError, InterruptedError):
                        continue
                    except OSError as exc:
                        error = exc
                    else:
                        del self._out[:done]
                        self._c['to_chardev'] += done
                        self._c['buffered'] = len(self._out)
                if error is not None:
                    self._chardev_down(f'write error: {error}')
                    return
        except Exception:  # pylint: disable=broad-except
            LOG.exception('%s: chardev writer failed', self.peer_id)
            self._chardev_down('writer failed')
        finally:
            self._thread_exit()

    # -- partner lifecycle ------------------------------------------------

    def _partner_reset(self, reason: str) -> None:
        """A D57 RESET notice: the partner went DOWN, reconnected or
        reset.  Counted and kept; nothing is flushed."""
        with self._lock:
            self._c['partner_resets'] += 1
            self.last_reset = reason
        LOG.info('%s: partner reset: %s', self.peer_id, reason)
