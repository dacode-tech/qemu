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
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Tuple

from . import schema, wire
from .endpoint import DEFAULT_DEADLINE_MS, Endpoint, monotonic_deadline
from .errors import LinkDown, LinkError, LinkTimeout, OversizeFrame
from .transport import Transport


LOG = logging.getLogger(__name__)

_SINK = ('DIR_IN', 'DIR_INOUT')
_SOURCE = ('DIR_OUT', 'DIR_INOUT')

PortRef = Tuple[str, str]   # (peer id, port name)


class _Relay(NamedTuple):
    """A relayed request waiting for its answer."""
    origin: 'Session'       # the requesting session
    corr: int               # its corr_id there
    port: int               # its port id there
    expiry: float           # monotonic deadline
    expect: str             # the response MsgType name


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

    def __init__(self, coord: 'Coordinator', transport: Transport,
                 allow_none: bool, name: str):
        super().__init__(coord.pb, transport, name,
                         coord.default_deadline_ms, coord.clock)
        self.coord = coord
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
        if scheme == 'none':
            if not self.allow_none:
                self._refuse('ERR_AUTH', 'auth "none" on a shared '
                             'transport')
        elif scheme == 'token':
            token = self.coord.token
            if token is None or not secrets.compare_digest(
                    hello.auth.credential, token):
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


class Coordinator:
    """
    The hub of a star of link sessions.

    :param caps: the capabilities it offers; defaults to `wire.CAPS`.
    :param token: the secret the ``token`` auth scheme must present;
        None refuses that scheme.
    :param pb: the schema module; defaults to `schema.load()`.
    :param on_reset: called as ``on_reset(peer_id, reason)`` on a RESET
        notice, on the session's reader thread.
    """

    def __init__(self, *, caps: Optional[Dict[str, int]] = None,
                 token: Optional[bytes] = None, pb: Any = None,
                 default_deadline_ms: int = DEFAULT_DEADLINE_MS,
                 clock: Optional[Callable[[], int]] = None,
                 on_reset: Optional[Callable[[str, str], None]] = None):
        self.pb = pb or schema.load()
        self.caps = dict(wire.CAPS if caps is None else caps)
        self.token = token
        self.default_deadline_ms = default_deadline_ms
        self.clock = clock or (lambda: 0)
        self.on_reset = on_reset
        self.stats: Dict[str, int] = {}
        self._lock = threading.Lock()
        self._links: Dict[PortRef, PortRef] = {}
        self._peers: Dict[str, Session] = {}
        self._sessions: List[Session] = []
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
            whether the transport is private (socketpair, loopback).
        """
        with self._lock:
            if self._closed:
                raise LinkError('coordinator closed')
            self._count += 1
            name = f'coord-{self._count}'
        sess = Session(self, transport,
                       transport.private if allow_none is None
                       else allow_none, name)
        sess._down_hooks.append(lambda reason: self._detach(sess))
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

    def close(self, reason: str = 'coordinator closing') -> None:
        """BYE to every session and close them."""
        with self._lock:
            self._closed = True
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

    def _detach(self, sess: Session) -> None:
        with self._lock:
            if sess.peer_id and self._peers.get(sess.peer_id) is sess:
                del self._peers[sess.peer_id]
            orphans = list(sess.relay.values())
            sess.relay.clear()
        for entry in orphans:
            env = self.pb.Envelope(corr_id=entry.corr, port=entry.port)
            entry.origin.send_error(env, 'ERR_CLOSED',
                                    f'peer {sess.peer_id} went down')

    def _on_reset(self, sess: Session, reason: str) -> None:
        if self.on_reset is not None:
            try:
                self.on_reset(sess.peer_id, reason)
            except Exception:  # pylint: disable=broad-except
                LOG.exception('on_reset failed')

    def _route(self, src: Session, name: str, env: Any,
               payload: bytes) -> None:
        # pylint: disable=too-many-locals,too-many-branches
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
                dst.relay_next += 1
                corr = dst.relay_next
                deadline = env.deadline_ms or self.default_deadline_ms
                self._expire(dst)
                dst.relay[corr] = _Relay(src, env.corr_id, env.port,
                                         monotonic_deadline(deadline),
                                         wire.RESPONSE[name])
        if refusal is not None:
            src._fail(env, *refusal)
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

    def _expire(self, sess: Session) -> None:
        """Drop relay entries past their deadline (coord._lock held)."""
        now = time.monotonic()
        for corr in [c for c, e in sess.relay.items() if e.expiry < now]:
            del sess.relay[corr]
            sess.stats['expired'] += 1

    def _respond(self, dst: Session, env: Any, payload: bytes) -> None:
        with self._lock:
            entry = dst.relay.pop(env.corr_id, None)
        if entry is None or entry.expiry < time.monotonic():
            dst.stats['late'] += 1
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
