# SPDX-License-Identifier: GPL-2.0-or-later
"""
The coordinator of topology v0: a star of sessions with relayed data.

Every peer has exactly one session, to the coordinator (section 7 of
interconnect-protocol.md).  The composition names point-to-point links
between ports of peers (`Coordinator.connect`); the coordinator binds
the linked ports at each peer's WELCOME and routes their traffic,
rewriting the port id and the ``corr_id`` per session.  It also owns
authentication and the handshake; time mastering (``time.lockstep``)
is reserved for U45/U47 and not implemented.

Relay rules:

- A request from a port goes to the linked port of the other peer with
  a fresh ``corr_id`` of that session and the remaining deadline; its
  RSP or ERROR comes back with the original ``corr_id`` and port id.
- An event (GPIO_LEVEL, IRQ, STREAM_DATA) is forwarded as is, with the
  originator's ``vtime_ns``.
- A request the coordinator cannot route is answered by it: the port is
  not bound (``ERR_UNKNOWN_PORT``), the message type is not negotiated
  or does not fit the port (``ERR_UNSUPPORTED``), or the linked peer is
  not attached or goes DOWN before answering (``ERR_CLOSED``).  An
  event it cannot route is dropped and counted.
- A response after the relayed deadline is dropped and counted.

Backpressure (U38): a session's reader never writes to another
session's transport.  Every session sends through a bounded queue that
its own writer thread drains (endpoint.py), so a slow or muted peer
blocks only its own writer.  Before relaying, the coordinator checks the
target:

- a request is answered ``ERR_BUSY`` when the target has
  ``max_relay`` relayed requests outstanding or ``max_queue_bytes``
  queued; an event is dropped and counted (``stats['dropped']`` of the
  source, ``stats['backpressure']`` of the target);
- a relayed request's deadline is capped at ``max_deadline_ms``; its
  entry expires at that deadline (the session's housekeeping wakes for
  the earliest expiry; also checked at each new relay); if the cap cut
  the requester's deadline, the requester then gets ``ERR_TIMEOUT``,
  otherwise it times out by itself;
- a session whose queue reaches twice ``max_queue_bytes`` (answers and
  PONGs past the check) goes DOWN: its peer does not read.

Liveness: each session runs the heartbeat of endpoint.py once WELCOMEd;
before that it must complete the handshake in ``handshake_timeout_ms``.
A session's housekeeping thread sleeps until the earliest of its next
heartbeat check, its handshake deadline and its earliest relay expiry,
so none of them waits for the heartbeat interval.
A peer whose session went DOWN may attach again with the same peer id:
a new session, ``seq`` from 1, nothing replayed; ``on_down`` reports
the DOWN.

Authentication (section 11), checked at HELLO in this order:

1. on a TLS transport the client certificate's single subject
   commonName must equal the HELLO's peer id, whatever the scheme;
2. with ``require_token=True``, a session on a transport that is not
   private must use scheme ``token`` (so ``tls`` cannot skip it);
3. scheme ``none``: private transport only (socketpair, loopback, an
   owner-only Unix socket); ``tls``: TLS transport only; ``token``: the
   U37 static ``token`` or a single-use token of `issue_token`.

Anything else is REFUSE ``ERR_AUTH``.  TCP is always mutual TLS
(transport.py), so a token adds to the certificate, never replaces it.

The coordinator's state is per instance; nothing is module-global, so
several coordinators can run in one process.
"""

# Session and Coordinator are one unit: the session calls back into the
# coordinator's routing and the coordinator drives the session's
# endpoint internals.
# pylint: disable=protected-access

import logging
import secrets
import threading
import time
from typing import (Any, Callable, Dict, List, NamedTuple, Optional, Set,
                    Tuple)

from . import schema, wire
from .endpoint import (DEFAULT_DEADLINE_MS, DEFAULT_HEARTBEAT_MISSES,
                       DEFAULT_HEARTBEAT_MS, Endpoint, check_heartbeat,
                       monotonic_deadline)
from .errors import LinkDown, LinkError, LinkTimeout, OversizeFrame, TlsError
from .transport import Listener, Transport


LOG = logging.getLogger(__name__)

_SINK = ('DIR_IN', 'DIR_INOUT')
_SOURCE = ('DIR_OUT', 'DIR_INOUT')

PortRef = Tuple[str, str]   # (peer id, port name)

DEFAULT_HANDSHAKE_TIMEOUT_MS = 10000
DEFAULT_MAX_RELAY = 1024
DEFAULT_MAX_QUEUE_BYTES = 4 * 1024 * 1024
DEFAULT_MAX_DEADLINE_MS = 60000
DEFAULT_TOKEN_TTL_MS = 60000
# Connections of one listener in their transport handshake (TLS) at
# once; more are closed at accept.  With the handshake timeout this
# bounds what unauthenticated clients can hold: 16 sockets and threads
# per listener for at most handshake_timeout each.  There is no
# per-address limit.
_MAX_HANDSHAKES = 16


class _Relay(NamedTuple):
    """A relayed request waiting for its answer."""
    origin: 'Session'       # the requesting session
    corr: int               # its corr_id there
    port: int               # its port id there
    expiry: float           # monotonic deadline
    expect: str             # the response MsgType name
    capped: bool            # the deadline was cut to max_deadline_ms


class _Decl:  # pylint: disable=too-few-public-methods
    __slots__ = ('name', 'kind', 'dir', 'width', 'id')

    def __init__(self, name: str, kind: Optional[str],
                 direction: Optional[str], width: int):
        self.name = name
        self.kind = kind
        self.dir = direction
        self.width = width
        self.id = 0


def _compatible(a: _Decl, b: _Decl) -> bool:
    if a.kind != b.kind or a.width != b.width:
        return False
    return (a.dir in _SOURCE and b.dir in _SINK) or \
        (b.dir in _SOURCE and a.dir in _SINK)


class Session(Endpoint):
    """The coordinator's end of one peer's session."""

    # pylint: disable=too-many-instance-attributes

    def __init__(self, coord: 'Coordinator', transport: Transport,
                 allow_none: bool, name: str):
        super().__init__(coord.pb, transport, name,
                         coord.default_deadline_ms, coord.clock,
                         heartbeat_ms=coord.heartbeat_ms,
                         heartbeat_misses=coord.heartbeat_misses,
                         max_backlog=2 * coord.max_queue_bytes)
        self.coord = coord
        self.started = time.monotonic()
        self.allow_none = allow_none
        self.state = 'hello'
        self.peer_id = ''     # set by HELLO
        self.peer_kind: Optional[str] = None
        self.caps: Dict[str, int] = {}
        self.minor = 0
        self.session_id = secrets.token_hex(8)
        self.decls: Dict[str, _Decl] = {}
        self.by_id: Dict[int, _Decl] = {}
        self.up = threading.Event()
        # corr_id of this session -> relayed request; guarded by
        # coord._lock
        self.relay: Dict[int, _Relay] = {}
        self.relay_next = 0   # corr_id allocator of relayed requests
        # when the housekeeping thread wakes next (None: not scheduled);
        # guarded by coord._lock
        self.sleep_until: Optional[float] = None

    def __repr__(self) -> str:
        return f'<Session {self.peer_id or self.name} {self.state}>'

    # -- handshake --------------------------------------------------------

    def _refuse(self, code: str, reason: str) -> None:
        env = wire.make(self.pb, 'MSG_REFUSE', vtime_ns=self.clock())
        env.refuse.code = self.pb.ErrorCode.Value(code)
        env.refuse.reason = wire.detail(reason)
        self.stats['refused'] += 1
        try:
            self.send(env)
        except LinkDown:
            pass
        raise LinkDown(f'refused: {code}: {reason}')

    def _hello(self, env: Any) -> None:
        pb = self.pb
        hello = env.hello
        if hello.major != wire.MAJOR:
            self._refuse('ERR_VERSION', f'major {hello.major}, '
                         f'coordinator speaks {wire.MAJOR}')
        scheme = hello.auth.scheme
        identity = self._transport.identity
        if self._transport.kind == 'tls' and identity != hello.peer_id:
            self._refuse('ERR_AUTH', f'client certificate names '
                         f'{identity!r}, not {hello.peer_id!r}')
        # the transport's own privacy, not allow_none: an attach()
        # override must not lift the token requirement
        if self.coord.require_token and not self._transport.private and \
           scheme != 'token':
            self._refuse('ERR_AUTH', f'auth {scheme!r}: this coordinator '
                         f'requires a token on a shared transport')
        if scheme == 'none':
            if not self.allow_none:
                self._refuse('ERR_AUTH', 'auth "none" on a shared '
                             'transport')
        elif scheme == 'tls':
            if self._transport.kind != 'tls' or identity is None:
                self._refuse('ERR_AUTH', 'auth "tls" without a verified '
                             'client certificate')
        elif scheme == 'token':
            if not self.coord._check_token(hello.peer_id,
                                           hello.auth.credential):
                self._refuse('ERR_AUTH', 'token rejected')
        else:
            self._refuse('ERR_AUTH', f'unknown auth scheme {scheme!r}')
        if not hello.peer_id:
            self._refuse('ERR_MALFORMED', 'empty peer_id')
        self.peer_id = hello.peer_id
        self.peer_kind = pb.PeerKind.Name(hello.peer_kind) \
            if hello.peer_kind in pb.PeerKind.values() else 'PEER_FOREIGN'
        self.minor = min(hello.minor, wire.MINOR)
        self.caps = wire.intersect(self.coord.caps, hello.caps)
        self.state = 'ports'

    def _ports(self, env: Any) -> None:
        pb = self.pb
        for decl in env.ports.decls:
            if not decl.name or decl.name in self.decls:
                self._refuse('ERR_MALFORMED',
                             f'port name {decl.name!r} empty or repeated')
            kind = pb.PortKind.Name(decl.kind) \
                if decl.kind in pb.PortKind.values() else None
            direction = pb.Direction.Name(decl.dir) \
                if decl.dir in pb.Direction.values() else None
            self.decls[decl.name] = _Decl(decl.name, kind, direction,
                                          decl.width)
        error = self.coord._admit(self)
        if error is not None:
            self._refuse(*error)
        welcome = wire.make(pb, 'MSG_WELCOME', vtime_ns=self.clock())
        welcome.welcome.major = wire.MAJOR
        welcome.welcome.minor = self.minor
        wire.add_caps(welcome.welcome.caps, self.caps)
        for decl in sorted(self.by_id.values(), key=lambda d: d.id):
            welcome.welcome.ports.add(name=decl.name,
                                      kind=pb.PortKind.Value(decl.kind),
                                      id=decl.id)
        welcome.welcome.quantum_ns = 0
        welcome.welcome.session_id = self.session_id
        self.state = 'up'
        self.send(welcome)
        self._arm()
        self.up.set()

    # -- receive ----------------------------------------------------------

    def _dispatch(self, env: Any, payload: bytes) -> None:
        name = wire.type_name(self.pb, env)
        if name == 'MSG_PING' and env.WhichOneof('body') == 'ping':
            rsp = wire.make(self.pb, 'MSG_PONG', corr_id=env.corr_id,
                            vtime_ns=self.clock())
            rsp.pong.nonce = env.ping.nonce
            self.send(rsp)
            return
        if name == 'MSG_PONG' and env.WhichOneof('body') == 'pong':
            # the answer to this session's heartbeat; PING is never
            # relayed, so no PONG is either
            self.stats['pong'] += 1
            return
        if self.state != 'up':
            expect = 'MSG_HELLO' if self.state == 'hello' else 'MSG_PORTS'
            if name != expect or env.WhichOneof('body') != wire.ARM[expect]:
                self._refuse('ERR_MALFORMED',
                             f'{name} before WELCOME; expected {expect}')
            if expect == 'MSG_HELLO':
                self._hello(env)
            else:
                self._ports(env)
            return
        fault = wire.check(self.pb, env, payload)
        if fault is not None:
            self._fail(env, *fault)
        elif name == 'MSG_BYE':
            raise LinkDown(f'bye received: {env.bye.reason}')
        elif name in wire.RESPONSES:
            self.coord._respond(self, env, payload)
        elif name == 'MSG_RESET':
            self.stats['reset'] += 1
            self.coord._on_reset(self, env.reset.reason)
        elif name in wire.TYPE_CAP:
            self.coord._route(self, name, env, payload)
        else:
            self._fail(env, 'ERR_UNSUPPORTED', f'{name} not served')

    def _fail(self, env: Any, code: str, detail: str) -> None:
        if wire.is_request(self.pb, env):
            self.send_error(env, code, detail)
        else:
            self.stats['dropped'] += 1
            LOG.debug('%s: dropped: %s %s', self.name, code, detail)

    # -- housekeeping -----------------------------------------------------

    def _housekeeping(self) -> bool:
        return True     # handshake deadline and relay expiry

    def _delay(self) -> Optional[float]:
        now = time.monotonic()
        due = []
        heartbeat = super()._delay()
        if heartbeat is not None:
            due.append(heartbeat)
        if self.state != 'up':
            due.append(self.started + self.coord.handshake_timeout_ms / 1000
                       - now)
        with self.coord._lock:
            if self.relay:
                due.append(min(e.expiry for e in self.relay.values()) - now)
            delay = min(due) if due else None
            self.sleep_until = None if delay is None else now + delay
        return delay

    def _tick(self) -> None:
        if self.state != 'up':
            limit = self.coord.handshake_timeout_ms / 1000
            if time.monotonic() - self.started >= limit:
                self.stats['handshake_timeout'] += 1
                self._go_down(f'handshake timeout: no WELCOME after '
                              f'{limit:g} s', flush=False)
                raise LinkDown('handshake timeout')
            return
        self.coord._expire_relays(self)
        super()._tick()

    def _alloc_corr(self) -> int:
        # heartbeat PINGs share the allocator of relayed requests
        with self.coord._lock:
            self.relay_next += 1
            return self.relay_next


class Coordinator:
    """
    The hub of a star of link sessions.

    :param caps: the capabilities it offers; defaults to `wire.CAPS`.
    :param token: the secret the ``token`` auth scheme must present;
        None refuses that scheme.
    :param pb: the schema module; defaults to `schema.load()`.
    :param on_reset: called as ``on_reset(peer_id, reason)`` on a RESET
        notice, on the session's reader thread.
    :param on_down: called as ``on_down(peer_id, reason)`` when an
        admitted peer's session goes DOWN (section 10: the port is
        detached and the run reports it), on the thread that saw it.
    :param heartbeat_ms: PING interval of each session once up; 0
        disables the heartbeat.
    :param heartbeat_misses: intervals without any received frame
        before a session goes DOWN.
    :param handshake_timeout_ms: time from attach to WELCOME.
    :param max_relay: relayed requests outstanding per target session.
    :param max_queue_bytes: send-queue bytes of a target session past
        which nothing more is relayed to it.
    :param max_deadline_ms: cap of a relayed request's deadline.
    :param require_token: refuse any scheme but ``token`` on a
        transport that is not private (TLS, a shared Unix socket), so a
        certificate holder must also present a token.
    """

    # pylint: disable=too-many-instance-attributes

    def __init__(self, *, caps: Optional[Dict[str, int]] = None,
                 token: Optional[bytes] = None, pb: Any = None,
                 default_deadline_ms: int = DEFAULT_DEADLINE_MS,
                 clock: Optional[Callable[[], int]] = None,
                 on_reset: Optional[Callable[[str, str], None]] = None,
                 on_down: Optional[Callable[[str, str], None]] = None,
                 heartbeat_ms: int = DEFAULT_HEARTBEAT_MS,
                 heartbeat_misses: int = DEFAULT_HEARTBEAT_MISSES,
                 handshake_timeout_ms: int = DEFAULT_HANDSHAKE_TIMEOUT_MS,
                 max_relay: int = DEFAULT_MAX_RELAY,
                 max_queue_bytes: int = DEFAULT_MAX_QUEUE_BYTES,
                 max_deadline_ms: int = DEFAULT_MAX_DEADLINE_MS,
                 require_token: bool = False):
        # pylint: disable=too-many-arguments,too-many-locals
        check_heartbeat(heartbeat_ms, heartbeat_misses)
        for key, value, low in (
                ('handshake_timeout_ms', handshake_timeout_ms, 1),
                ('max_relay', max_relay, 1),
                ('max_queue_bytes', max_queue_bytes, wire.MAX_FRAME + 4),
                ('max_deadline_ms', max_deadline_ms, 1)):
            if not isinstance(value, int) or value < low:
                raise ValueError(f'{key} {value!r}')
        self.pb = pb or schema.load()
        self.caps = dict(wire.CAPS if caps is None else caps)
        self.token = token
        self.default_deadline_ms = default_deadline_ms
        self.clock = clock or (lambda: 0)
        self.on_reset = on_reset
        self.on_down = on_down
        self.heartbeat_ms = heartbeat_ms
        self.heartbeat_misses = heartbeat_misses
        self.handshake_timeout_ms = handshake_timeout_ms
        self.max_relay = max_relay
        self.max_queue_bytes = max_queue_bytes
        self.max_deadline_ms = max_deadline_ms
        self.require_token = bool(require_token)
        self.stats: Dict[str, int] = {}
        self._lock = threading.Lock()
        self._links: Dict[PortRef, PortRef] = {}
        self._peers: Dict[str, Session] = {}
        self._sessions: List[Session] = []
        self._tokens: Dict[bytes, Tuple[str, float]] = {}
        self._listeners: List[Listener] = []
        self._helpers: Set[threading.Thread] = set()
        self._count = 0
        self._closed = False

    def _bump(self, key: str) -> None:
        with self._lock:
            self.stats[key] = self.stats.get(key, 0) + 1

    # -- composition ------------------------------------------------------

    def connect(self, peer_a: str, port_a: str, peer_b: str,
                port_b: str) -> None:
        """
        Link two ports of two peers, before either peer attaches (v0
        has no re-announcement of ports).  A port joins one link.
        """
        a, b = (peer_a, port_a), (peer_b, port_b)
        with self._lock:
            if peer_a == peer_b:
                raise ValueError('a link joins two different peers')
            for ref in (a, b):
                if ref in self._links:
                    raise ValueError(f'port {ref} is already linked')
                if ref[0] in self._peers:
                    raise ValueError(f'peer {ref[0]} is already attached')
            self._links[a] = b
            self._links[b] = a

    def attach(self, transport: Transport,
               allow_none: Optional[bool] = None) -> Session:
        """
        Start a session on the coordinator's end of ``transport``.

        :param allow_none: accept auth scheme ``none``; defaults to
            whether the transport is private (socketpair, loopback, an
            owner-only Unix socket whose peer has this uid).
        """
        with self._lock:
            if self._closed:
                raise LinkError('coordinator closed')
            self._count += 1
            name = f'coord-{self._count}'
        sess = Session(self, transport,
                       transport.private if allow_none is None
                       else allow_none, name)
        sess._down_hooks.append(lambda reason: self._detach(sess, reason))
        with self._lock:
            self._sessions.append(sess)
        sess._start_reader()
        return sess

    def session(self, peer_id: str) -> Optional[Session]:
        """The attached session of ``peer_id`` (handshake at PORTS or
        later), or None."""
        with self._lock:
            return self._peers.get(peer_id)

    def wait_peer(self, peer_id: str, timeout: float = 5.0) -> Session:
        """Wait until ``peer_id`` has completed its handshake."""
        end = time.monotonic() + timeout
        while True:
            sess = self.session(peer_id)
            if sess is not None and sess.up.is_set():
                return sess
            if time.monotonic() >= end:
                raise LinkTimeout(f'peer {peer_id} did not attach')
            time.sleep(0.005)

    def issue_token(self, peer_id: str,
                    ttl_ms: int = DEFAULT_TOKEN_TTL_MS) -> bytes:
        """
        A fresh secret for one out-of-band peer (auth scheme ``token``):
        32 random bytes, valid for one HELLO of ``peer_id`` within
        ``ttl_ms``.  The first HELLO whose token check sees it consumes
        it, accepted or not; a reconnect needs a new token.  Pass it to the
        peer over a channel the coordinator trusts.
        """
        if not peer_id or not isinstance(ttl_ms, int) or ttl_ms <= 0:
            raise ValueError(f'issue_token({peer_id!r}, {ttl_ms!r})')
        token = secrets.token_bytes(32)
        with self._lock:
            now = time.monotonic()
            for key in [k for k, (_, exp) in self._tokens.items()
                        if exp <= now]:
                del self._tokens[key]
            self._tokens[token] = (peer_id, now + ttl_ms / 1000)
        return token

    def _check_token(self, peer_id: str, credential: bytes) -> bool:
        """Accept the static token or consume an issued one."""
        if self.token is not None and \
           secrets.compare_digest(credential, self.token):
            return True
        with self._lock:
            now = time.monotonic()
            for token in list(self._tokens):
                if secrets.compare_digest(credential, token):
                    owner, expiry = self._tokens.pop(token)
                    return owner == peer_id and now < expiry
        return False

    def listen(self, listener: Listener) -> None:
        """
        Accept peers on ``listener`` (`UnixListener`, `TlsListener`) in a
        thread until `close`, which closes the listener.  Each accepted
        transport is attached; a failed TLS handshake is counted in
        ``stats['tls_failed']`` (another rejection, including an
        `OSError` or an unexpected error, in ``stats['rejected']``) and
        leaves no session.
        """
        with self._lock:
            if self._closed:
                raise LinkError('coordinator closed')
            self._listeners.append(listener)
            self._count += 1
            name = f'link-listen-{self._count}'
            thread = threading.Thread(target=self._accept_loop,
                                      args=(listener,), daemon=True,
                                      name=name)
            # started under the lock: close() never sees an unstarted one
            thread.start()
            self._helpers.add(thread)

    def _accept_loop(self, listener: Listener) -> None:
        busy = threading.BoundedSemaphore(_MAX_HANDSHAKES)
        while not self._closed and not listener.closed:
            try:
                conn = listener._accept_raw(0.1)
            except Exception:   # pylint: disable=broad-except
                # never ends the loop: log, back off, retry
                LOG.exception('accept failed')
                time.sleep(0.1)
                continue
            if conn is None:
                continue
            # released by the handshake thread
            # pylint: disable-next=consider-using-with
            if not busy.acquire(blocking=False):
                conn.close()
                self._bump('rejected')
                continue
            thread = threading.Thread(
                target=self._handshake, args=(listener, conn, busy),
                daemon=True, name='link-accept')
            with self._lock:
                # close() snapshots the helpers after setting _closed
                if self._closed:
                    busy.release()
                    conn.close()
                    break
                thread.start()
                self._helpers.add(thread)
        with self._lock:
            self._helpers.discard(threading.current_thread())

    def _handshake(self, listener: Listener, conn: Any,
                   busy: threading.BoundedSemaphore) -> None:
        transport = None
        try:
            try:
                transport = listener._wrap(conn)
            except TlsError as exc:
                self._bump('tls_failed')
                LOG.info('%s: %s', listener.kind, exc)
            except (LinkError, OSError) as exc:
                self._bump('rejected')
                LOG.info('%s: %s', listener.kind, exc)
            except Exception:   # pylint: disable=broad-except
                self._bump('rejected')
                LOG.exception('%s: handshake failed', listener.kind)
            if transport is not None:
                try:
                    self.attach(transport)
                except Exception as exc:  # pylint: disable=broad-except
                    if not isinstance(exc, LinkError):
                        LOG.exception('%s: attach failed', listener.kind)
                    transport.close()
        finally:
            if transport is None:
                try:
                    conn.close()    # idempotent; _wrap may have closed it
                except OSError:
                    pass
            busy.release()
            with self._lock:
                self._helpers.discard(threading.current_thread())

    def close(self, reason: str = 'coordinator closing') -> None:
        """Stop listening, BYE to every session and close them."""
        with self._lock:
            self._closed = True
            listeners = list(self._listeners)
        for listener in listeners:
            listener.close()    # also aborts handshakes in progress
        with self._lock:
            helpers = list(self._helpers)
        for thread in helpers:
            if thread is not threading.current_thread():
                thread.join(5)
        with self._lock:
            sessions = list(self._sessions)
        for sess in sessions:
            if sess.state == 'up' and not sess.is_down:
                env = wire.make(self.pb, 'MSG_BYE', vtime_ns=self.clock())
                env.bye.reason = reason
                try:
                    sess.send(env)
                except LinkDown:
                    pass
            sess.close(reason)

    # -- session callbacks ------------------------------------------------

    def _admit(self, sess: Session) -> Optional[Tuple[str, str]]:
        """Register a peer at PORTS and bind its linked ports."""
        with self._lock:
            if self._closed:
                return 'ERR_CLOSED', 'coordinator closed'
            if sess.peer_id in self._peers:
                return 'ERR_BUSY', f'peer id {sess.peer_id} in use'
            next_id = 1
            for decl in sess.decls.values():
                if decl.kind not in wire.KIND or decl.dir is None or \
                   decl.dir == 'DIR_UNSPECIFIED':
                    continue
                if wire.KIND[decl.kind][0] not in sess.caps:
                    continue
                if (decl.kind in wire.LINE_KINDS) != (decl.width > 0):
                    continue
                other = self._links.get((sess.peer_id, decl.name))
                if other is None:
                    continue
                peer = self._peers.get(other[0])
                if peer is not None:
                    them = peer.decls.get(other[1])
                    if them is None or not them.id or \
                       not _compatible(decl, them):
                        continue
                decl.id = next_id
                sess.by_id[next_id] = decl
                next_id += 1
            self._peers[sess.peer_id] = sess
        return None

    def _detach(self, sess: Session, reason: str) -> None:
        admitted = False
        with self._lock:
            if sess.peer_id and self._peers.get(sess.peer_id) is sess:
                del self._peers[sess.peer_id]
                admitted = True
            if sess in self._sessions:
                self._sessions.remove(sess)
            orphans = list(sess.relay.values())
            sess.relay.clear()
        for entry in orphans:
            env = self.pb.Envelope(corr_id=entry.corr, port=entry.port)
            entry.origin.send_error(env, 'ERR_CLOSED',
                                    f'peer {sess.peer_id} went down')
        if admitted and self.on_down is not None:
            try:
                self.on_down(sess.peer_id, reason)
            except Exception:  # pylint: disable=broad-except
                LOG.exception('on_down failed')

    def _on_reset(self, sess: Session, reason: str) -> None:
        if self.on_reset is not None:
            try:
                self.on_reset(sess.peer_id, reason)
            except Exception:  # pylint: disable=broad-except
                LOG.exception('on_reset failed')

    def _route(self, src: Session, name: str, env: Any,
               payload: bytes) -> None:
        # pylint: disable=too-many-locals,too-many-branches
        # pylint: disable=too-many-statements
        decl = src.by_id.get(env.port)
        if decl is None:
            src._fail(env, 'ERR_UNKNOWN_PORT', f'port id {env.port}')
            return
        if wire.TYPE_CAP[name] not in src.caps:
            src._fail(env, 'ERR_UNSUPPORTED', f'{name} not negotiated')
            return
        if decl.kind not in wire.KIND or \
           name not in wire.KIND[decl.kind][1] or decl.dir not in _SOURCE:
            src._fail(env, 'ERR_UNSUPPORTED',
                      f'{name} from port {decl.name}')
            return
        if decl.kind in wire.LINE_KINDS and \
           wire.body(env, name).line >= decl.width:
            src.stats['bad_line'] += 1
            return
        request = name in wire.RESPONSE
        refusal = None
        expired: List[_Relay] = []
        full = False
        with self._lock:
            peer_id, port_name = self._links[(src.peer_id, decl.name)]
            dst = self._peers.get(peer_id)
            them = dst.decls.get(port_name) if dst is not None else None
            # dst.up: WELCOME has been sent, so dst may receive traffic
            if dst is None or not dst.up.is_set() or dst.is_down or \
               them is None or not them.id:
                refusal = ('ERR_CLOSED',
                           f'{port_name} of {peer_id} is not attached')
            elif them.dir not in _SINK:
                refusal = ('ERR_UNSUPPORTED',
                           f'{port_name} of {peer_id} is no sink')
            elif request:
                expired = self._expire(dst)
                if len(dst.relay) >= self.max_relay:
                    refusal = ('ERR_BUSY', f'{peer_id}: {len(dst.relay)} '
                               f'relayed requests outstanding')
                elif dst.backlog >= self.max_queue_bytes:
                    refusal = ('ERR_BUSY', f'{peer_id}: send queue full')
                else:
                    dst.relay_next += 1
                    corr = dst.relay_next
                    asked = env.deadline_ms or self.default_deadline_ms
                    deadline = min(asked, self.max_deadline_ms)
                    expiry = monotonic_deadline(deadline)
                    dst.relay[corr] = _Relay(src, env.corr_id, env.port,
                                             expiry, wire.RESPONSE[name],
                                             deadline < asked)
                    if dst.sleep_until is None or expiry < dst.sleep_until:
                        dst.sleep_until = expiry
                        dst._wake.set()
            else:
                full = dst.backlog >= self.max_queue_bytes
        self._timeout(expired)
        if refusal is not None:
            if refusal[0] == 'ERR_BUSY':
                assert dst is not None
                dst.stats['backpressure'] += 1
            src._fail(env, *refusal)
            return
        if full:
            assert dst is not None
            dst.stats['backpressure'] += 1
            src.stats['dropped'] += 1
            return
        assert dst is not None and them is not None
        fwd = self.pb.Envelope()
        fwd.CopyFrom(env)
        fwd.port = them.id
        if request:
            fwd.corr_id = corr
            fwd.deadline_ms = deadline
        # A failure to send to dst is dst's or the relay's, never src's:
        # src's session stays up and gets an ERROR or a dropped count.
        try:
            dst.send(fwd, payload)
        except (LinkDown, OversizeFrame) as exc:
            code = 'ERR_CLOSED' if isinstance(exc, LinkDown) \
                else 'ERR_INTERNAL'
            if request:
                with self._lock:
                    lost = dst.relay.pop(corr, None)
                if lost is not None:
                    src.send_error(env, code, f'relay to {peer_id}: {exc}')
            else:
                src.stats['dropped'] += 1

    def _expire(self, sess: Session) -> List[_Relay]:
        """Drop relay entries past their deadline (coord._lock held);
        return them for `_timeout`."""
        now = time.monotonic()
        expired = []
        for corr in [c for c, e in sess.relay.items() if e.expiry <= now]:
            expired.append(sess.relay.pop(corr))
            sess.stats['expired'] += 1
        return expired

    def _expire_relays(self, sess: Session) -> None:
        with self._lock:
            expired = self._expire(sess)
        self._timeout(expired)

    def _timeout(self, expired: List[_Relay]) -> None:
        """Answer expired relayed requests whose deadline the relay
        capped with ERR_TIMEOUT; for the others the requester's own
        deadline is the same, it times out by itself (U37 behaviour)."""
        for entry in expired:
            if not entry.capped:
                continue
            env = self.pb.Envelope(corr_id=entry.corr, port=entry.port)
            entry.origin.send_error(env, 'ERR_TIMEOUT',
                                    'relayed request expired')

    def _respond(self, dst: Session, env: Any, payload: bytes) -> None:
        with self._lock:
            entry = dst.relay.pop(env.corr_id, None)
        if entry is None:
            dst.stats['late'] += 1
            return
        if entry.expiry < time.monotonic():
            # expired, not yet swept: the requester's own deadline may
            # be longer than the capped one
            dst.stats['late'] += 1
            dst.stats['expired'] += 1
            self._timeout([entry])
            return
        req = self.pb.Envelope(corr_id=entry.corr, port=entry.port)
        name = wire.type_name(self.pb, env)
        if name not in (entry.expect, 'MSG_ERROR'):
            dst.stats['wrong_response'] += 1
            entry.origin.send_error(req, 'ERR_MALFORMED',
                                    f'{dst.peer_id} answered {name} where '
                                    f'{entry.expect} was due')
            return
        fwd = self.pb.Envelope()
        fwd.CopyFrom(env)
        fwd.corr_id = entry.corr
        fwd.port = entry.port
        try:
            entry.origin.send(fwd, payload)
        except LinkDown:
            entry.origin.stats['dropped'] += 1
        except OversizeFrame as exc:
            entry.origin.send_error(req, 'ERR_INTERNAL', f'relay: {exc}')
