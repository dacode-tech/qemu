# SPDX-License-Identifier: GPL-2.0-or-later
"""
The peer side of a link: one session to the coordinator.

A `PeerLink` declares the ports its emulator exports, runs the
handshake (HELLO, PORTS, then WELCOME or REFUSE) and then offers typed
operations on the bound ports:

======  ==========================  ===================================
kind    initiator / source side     target / sink handler (`Port`)
======  ==========================  ===================================
mmio    `mmio_read`, `mmio_write`   ``read(addr, size) -> int``,
                                    ``write(addr, size, value)``
mem     `mem_read`, `mem_write`     ``read(addr, length) -> bytes``,
                                    ``write(addr, data)``
gpio    `set_level`                 ``event(line, level, vtime_ns)``
irq     `set_level`                 ``event(line, level, vtime_ns)``
uart,   `stream_send`               ``event(data, vtime_ns)``
can,
eth
======  ==========================  ===================================

A handler runs on the link's reader thread and must not issue a request
on the same link.  A request handler answers ERROR by raising a
`RemoteError` subclass (e.g. `BusError`); any other exception is caught
at that boundary and answered with ``ERR_INTERNAL``, so no Python
exception leaves the link thread.

Time sync messages (CLAIM, GRANT, WAITING, CLOCK) are part of the
schema but not of this implementation (U45/U47): this peer does not
advertise ``time.lockstep`` and drops them.

Liveness (U38): once WELCOMEd, the peer PINGs the coordinator every
``heartbeat_ms`` and goes DOWN when no frame of any kind has arrived
for ``heartbeat_ms * heartbeat_misses``, even while another thread is
blocked sending (endpoint.py).  A session that went
DOWN stays DOWN; `reconnect` starts a new session with the same ports
and configuration: a new HELLO, ``seq`` from 1, no replay of anything
the old session had in flight.
"""

import dataclasses
import logging
import random
import ssl
import threading
import time
from typing import Any, Callable, Dict, Iterable, Optional, Tuple

from . import schema, wire
from .endpoint import (DEFAULT_DEADLINE_MS, DEFAULT_HEARTBEAT_MISSES,
                       DEFAULT_HEARTBEAT_MS, Endpoint, code_name)
from .errors import (InternalError, LinkDown, LinkError, LinkTimeout,
                     MalformedError, Refused, RemoteError, TlsError,
                     UnknownPortError, UnsupportedError)
from .transport import Transport


LOG = logging.getLogger(__name__)

KINDS = {
    'mmio': 'PORT_MMIO',
    'mem': 'PORT_MEM',
    'gpio': 'PORT_GPIO',
    'irq': 'PORT_IRQ_LINE',
    'uart': 'PORT_UART',
    'can': 'PORT_CAN',
    'eth': 'PORT_ETH',
}
DIRECTIONS = {'in': 'DIR_IN', 'out': 'DIR_OUT', 'inout': 'DIR_INOUT'}
PEER_KINDS = {'qemu': 'PEER_QEMU', 'python': 'PEER_PYTHON',
              'foreign': 'PEER_FOREIGN'}
_SINK = ('DIR_IN', 'DIR_INOUT')
_SOURCE = ('DIR_OUT', 'DIR_INOUT')


@dataclasses.dataclass
class Port:
    """One port a peer exports; see the module table for handlers."""
    name: str
    kind: str
    direction: str
    width: int = 0
    read: Optional[Callable[..., Any]] = None
    write: Optional[Callable[..., Any]] = None
    event: Optional[Callable[..., Any]] = None

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name:
            raise ValueError(f'port name {self.name!r}')
        if not isinstance(self.width, int) or \
           not 0 <= self.width <= 0xffffffff:
            raise ValueError(f'port {self.name}: width {self.width!r}')
        if self.kind not in KINDS:
            raise ValueError(f'port {self.name}: unknown kind {self.kind}')
        if self.direction not in DIRECTIONS:
            raise ValueError(
                f'port {self.name}: unknown direction {self.direction}')
        if (KINDS[self.kind] in wire.LINE_KINDS) != (self.width > 0):
            raise ValueError(f'port {self.name}: width {self.width} for '
                             f'a {self.kind} port')

    @property
    def wire_kind(self) -> str:
        """The wire PortKind name."""
        return KINDS[self.kind]

    @property
    def wire_dir(self) -> str:
        """The wire Direction name."""
        return DIRECTIONS[self.direction]


class PeerLink(Endpoint):
    """
    A peer's session with the coordinator.

    :param transport: the peer's end of a transport.
    :param peer_id: the peer's name in the coordinator's composition.
    :param ports: the ports the peer exports (unique names).
    :param kind: ``'python'``, ``'qemu'`` or ``'foreign'``.
    :param auth: ``(scheme, credential)``: ``('none', b'')`` is accepted
        only on a private transport (socketpair, loopback, an owner-only
        Unix socket); ``('tls', b'')`` on a TLS transport whose client
        certificate names ``peer_id``, unless the coordinator requires
        a token; ``('token', secret)`` with a coordinator token
        (`Coordinator.issue_token`).
    :param caps: capabilities to offer; defaults to `wire.CAPS`.
    :param pb: the schema module; defaults to `schema.load()`.
    :param clock: the peer's virtual time in ns, stamped on each frame.
    :param heartbeat_ms: PING interval once up; 0 disables the heartbeat.
    :param heartbeat_misses: intervals without any received frame
        before the session goes DOWN.
    """

    def __init__(self, transport: Transport, peer_id: str,
                 ports: Iterable[Port] = (), *, kind: str = 'python',
                 auth: Tuple[str, bytes] = ('none', b''),
                 caps: Optional[Dict[str, int]] = None,
                 major: int = wire.MAJOR, minor: int = wire.MINOR,
                 pb: Any = None,
                 default_deadline_ms: int = DEFAULT_DEADLINE_MS,
                 clock: Optional[Callable[[], int]] = None,
                 heartbeat_ms: int = DEFAULT_HEARTBEAT_MS,
                 heartbeat_misses: int = DEFAULT_HEARTBEAT_MISSES):
        super().__init__(pb or schema.load(), transport, peer_id,
                         default_deadline_ms, clock,
                         heartbeat_ms=heartbeat_ms,
                         heartbeat_misses=heartbeat_misses)
        self.peer_id = peer_id
        self._config: Dict[str, Any] = {
            'kind': kind, 'caps': caps, 'major': major, 'minor': minor,
            'default_deadline_ms': default_deadline_ms, 'clock': clock,
            'heartbeat_ms': heartbeat_ms,
            'heartbeat_misses': heartbeat_misses}
        self.ports: Dict[str, Port] = {}
        for port in ports:
            if port.name in self.ports:
                raise ValueError(f'duplicate port {port.name}')
            self.ports[port.name] = port
        self._kind = PEER_KINDS[kind]
        self._auth = auth
        self._offer = dict(wire.CAPS if caps is None else caps)
        self._major = major
        self._minor = minor
        self._welcome = threading.Event()
        self._down_hooks.append(lambda reason: self._welcome.set())
        self.refused: Optional[Refused] = None
        self.session_id: Optional[str] = None
        self.version: Optional[Tuple[int, int]] = None
        self.caps: Dict[str, int] = {}
        self.bound: Dict[str, int] = {}     # port name -> id
        self._by_id: Dict[int, Port] = {}

    # -- session ----------------------------------------------------------

    def start(self, timeout: float = 5.0) -> 'PeerLink':
        """
        Run the handshake.

        :raise Refused: the coordinator answered REFUSE.
        :raise LinkTimeout: no WELCOME within ``timeout`` seconds; the
            link is closed.
        :raise TlsError: the session ended on a TLS error (e.g. the
            coordinator rejected the client certificate).
        :raise LinkDown: the session ended first.
        """
        pb = self.pb
        # Build both frames before the reader thread starts, so a bad
        # argument fails here and leaves no thread behind.
        hello = wire.make(pb, 'MSG_HELLO', vtime_ns=self.clock())
        hello.hello.major = self._major
        hello.hello.minor = self._minor
        hello.hello.peer_kind = pb.PeerKind.Value(self._kind)
        hello.hello.peer_id = self.peer_id
        hello.hello.auth.scheme = self._auth[0]
        hello.hello.auth.credential = self._auth[1]
        wire.add_caps(hello.hello.caps, self._offer)
        ports = wire.make(pb, 'MSG_PORTS', vtime_ns=self.clock())
        for port in self.ports.values():
            ports.ports.decls.add(name=port.name,
                                  kind=pb.PortKind.Value(port.wire_kind),
                                  dir=pb.Direction.Value(port.wire_dir),
                                  width=port.width)
        wire.encode(hello)
        wire.encode(ports)
        self._start_reader()
        self.send_frames([(hello, b''), (ports, b'')])
        if not self._welcome.wait(timeout):
            self.close('handshake timeout')
            raise LinkTimeout(f'no WELCOME in {timeout} s')
        if self.refused is not None:
            raise self.refused
        if self.is_down:
            if isinstance(self._down_exc, ssl.SSLError):
                raise TlsError(f'{self.name}: {self.down_reason}')
            raise LinkDown(f'{self.name}: {self.down_reason}')
        return self

    def reconnect(self, transport: Transport,
                  auth: Optional[Tuple[str, bytes]] = None,
                  timeout: float = 5.0) -> 'PeerLink':
        """
        A new session of this peer over ``transport``, once this one is
        DOWN: the same peer id, ports (and their handlers) and settings,
        a new HELLO, ``seq`` from 1 and no state replayed.  ``auth``
        replaces the credential (a token is single-use).  This object
        stays DOWN; the coordinator accepts the peer id again once it
        has seen the old session DOWN (until then: REFUSE ``ERR_BUSY``).

        :raise LinkError: this session is not DOWN.
        :raise: as `start`.
        """
        if not self.is_down:
            raise LinkError(f'{self.name}: session still up; close it first')
        new = PeerLink(transport, self.peer_id, self.ports.values(),
                       auth=self._auth if auth is None else auth,
                       pb=self.pb, **self._config)
        return new.start(timeout)

    def bye(self, reason: str = '') -> None:
        """Send BYE and close the session."""
        env = wire.make(self.pb, 'MSG_BYE', vtime_ns=self.clock())
        env.bye.reason = reason
        try:
            self.send(env)
        finally:
            self.close(f'bye sent: {reason}')

    def ping(self, deadline_ms: Optional[int] = None) -> float:
        """Round trip of a PING to the coordinator, in seconds."""
        nonce = random.getrandbits(63)
        env = wire.make(self.pb, 'MSG_PING', vtime_ns=self.clock())
        env.ping.nonce = nonce
        start = time.monotonic()
        rsp, _ = self.request(env, deadline_ms=deadline_ms)
        if rsp.type != self.pb.MSG_PONG or rsp.pong.nonce != nonce:
            raise InternalError('PONG does not echo the nonce')
        return time.monotonic() - start

    def notify_reset(self, reason: str = '') -> None:
        """Send the RESET notice: this side's port state was reset."""
        env = wire.make(self.pb, 'MSG_RESET', vtime_ns=self.clock())
        env.reset.reason = reason
        self.send(env)

    # -- initiator / source operations ------------------------------------

    def _out(self, name: str, kinds: Iterable[str]) -> Port:
        port = self.ports.get(name)
        if port is None or name not in self.bound:
            raise UnknownPortError(f'port {name} is not bound')
        if port.wire_kind not in kinds:
            raise UnsupportedError(f'port {name} is a {port.kind} port')
        if port.wire_dir not in _SOURCE:
            raise UnsupportedError(f'port {name} is an input')
        return port

    def _req(self, name: str, port: Port, **fields: Any) -> Any:
        env = wire.make(self.pb, name, port=self.bound[port.name],
                        vtime_ns=self.clock())
        for key, value in fields.items():
            setattr(wire.body(env, name), key, value)
        return env

    def mmio_read(self, port: str, addr: int, size: int,
                  deadline_ms: Optional[int] = None) -> int:
        """Read ``size`` bytes at ``addr`` of the port's target."""
        p = self._out(port, ('PORT_MMIO',))
        env = self._req('MSG_MMIO_READ_REQ', p, addr=addr, size=size)
        rsp, _ = self.request(env, deadline_ms=deadline_ms)
        return int(rsp.mmio_read_rsp.value)

    def mmio_write(self, port: str, addr: int, size: int, value: int,
                   deadline_ms: Optional[int] = None) -> None:
        """Write ``value`` (``size`` bytes) at ``addr``."""
        p = self._out(port, ('PORT_MMIO',))
        env = self._req('MSG_MMIO_WRITE_REQ', p, addr=addr, size=size,
                        value=value)
        self.request(env, deadline_ms=deadline_ms)

    def mem_read(self, port: str, addr: int, length: int,
                 deadline_ms: Optional[int] = None) -> bytes:
        """Read ``length`` bytes; split into requests of at most
        `wire.MAX_MEM_CHUNK` bytes, each with its own deadline."""
        p = self._out(port, ('PORT_MEM',))
        out = []
        done = 0
        while done < length:
            chunk = min(length - done, wire.MAX_MEM_CHUNK)
            env = self._req('MSG_MEM_READ_REQ', p, addr=addr + done,
                            len=chunk)
            _, payload = self.request(env, deadline_ms=deadline_ms)
            if len(payload) != chunk:
                raise MalformedError(f'{len(payload)} bytes for {chunk}')
            out.append(payload)
            done += chunk
        return b''.join(out)

    def mem_write(self, port: str, addr: int, data: bytes,
                  deadline_ms: Optional[int] = None) -> None:
        """Write ``data``; split like `mem_read`."""
        p = self._out(port, ('PORT_MEM',))
        for off in range(0, len(data), wire.MAX_MEM_CHUNK):
            env = self._req('MSG_MEM_WRITE_REQ', p, addr=addr + off)
            self.request(env, data[off:off + wire.MAX_MEM_CHUNK],
                         deadline_ms=deadline_ms)

    def set_level(self, port: str, line: int, level: bool) -> None:
        """Send a GPIO_LEVEL or IRQ event (by the port's kind)."""
        p = self._out(port, wire.LINE_KINDS)
        if not 0 <= line < p.width:
            raise ValueError(f'line {line} of a {p.width}-line port')
        name = 'MSG_GPIO_LEVEL' if p.wire_kind == 'PORT_GPIO' else 'MSG_IRQ'
        self.send(self._req(name, p, line=line, level=bool(level)))

    def stream_send(self, port: str, data: bytes) -> None:
        """
        Send STREAM_DATA.  A UART byte stream is split into events of at
        most `wire.MAX_STREAM_CHUNK` bytes; a CAN or Ethernet frame is
        one event and must fit that cap (`ValueError` otherwise).
        """
        p = self._out(port, ('PORT_UART', 'PORT_CAN', 'PORT_ETH'))
        data = bytes(data)
        if not data:
            raise ValueError('empty stream data')
        if p.wire_kind != 'PORT_UART' and len(data) > wire.MAX_STREAM_CHUNK:
            raise ValueError(f'{p.kind} frame of {len(data)} bytes over '
                             f'{wire.MAX_STREAM_CHUNK}')
        for off in range(0, len(data), wire.MAX_STREAM_CHUNK):
            self.send(self._req('MSG_STREAM_DATA', p),
                      data[off:off + wire.MAX_STREAM_CHUNK])

    # -- receive ----------------------------------------------------------

    def _dispatch(self, env: Any, payload: bytes) -> None:
        name = wire.type_name(self.pb, env)
        if name == 'MSG_PING':
            self._pong(env)
        elif name == 'MSG_PONG' and env.WhichOneof('body') == 'pong':
            self._complete(env, payload)
        elif name == 'MSG_BYE':
            raise LinkDown(f'bye received: {env.bye.reason}')
        elif not self._welcome.is_set():
            self._handshake(name, env)
        else:
            fault = wire.check(self.pb, env, payload)
            if fault is not None:
                self._fail(env, *fault)
            elif name in wire.RESPONSES:
                self._complete(env, payload)
            elif name in wire.TYPE_CAP and name not in (
                    'MSG_CLAIM', 'MSG_GRANT', 'MSG_WAITING'):
                self._serve(name, env, payload)
            else:
                self._fail(env, 'ERR_UNSUPPORTED', f'{name} not served')

    def _handshake(self, name: Optional[str], env: Any) -> None:
        pb = self.pb
        if name == 'MSG_REFUSE' and env.WhichOneof('body') == 'refuse':
            self.refused = Refused(code_name(pb, env.refuse.code),
                                   env.refuse.reason)
            raise LinkDown(f'refused: {self.refused}')
        if name != 'MSG_WELCOME' or env.WhichOneof('body') != 'welcome':
            self.stats['dropped'] += 1
            return
        welcome = env.welcome
        if welcome.major != self._major or welcome.minor > self._minor:
            raise LinkDown(f'WELCOME version {welcome.major}.'
                           f'{welcome.minor} for HELLO {self._major}.'
                           f'{self._minor}')
        caps: Dict[str, int] = {}
        for cap in welcome.caps:
            if cap.name in caps or \
               not 0 < cap.version <= self._offer.get(cap.name, 0):
                raise LinkDown(f'WELCOME capability {cap.name}/'
                               f'{cap.version} was not offered')
            caps[cap.name] = cap.version
        bound: Dict[str, int] = {}
        by_id: Dict[int, Port] = {}
        for binding in welcome.ports:
            port = self.ports.get(binding.name)
            if port is None or binding.id == 0 or binding.id in by_id or \
               binding.name in bound or \
               binding.kind != pb.PortKind.Value(port.wire_kind):
                raise LinkDown(f'WELCOME binding {binding.name}/'
                               f'{binding.id} is invalid')
            bound[port.name] = binding.id
            by_id[binding.id] = port
        self.version = (welcome.major, welcome.minor)
        self.session_id = welcome.session_id
        self.caps = caps
        self.bound = bound
        self._by_id = by_id
        self._arm()
        self._welcome.set()

    def _pong(self, env: Any) -> None:
        rsp = wire.make(self.pb, 'MSG_PONG', corr_id=env.corr_id,
                        vtime_ns=self.clock())
        rsp.pong.nonce = env.ping.nonce
        self.send(rsp)

    def _fail(self, env: Any, code: str, detail: str) -> None:
        """Answer a request with ERROR; drop anything else."""
        if wire.is_request(self.pb, env):
            self.send_error(env, code, detail)
        else:
            self.stats['dropped'] += 1
            LOG.debug('%s: dropped: %s %s', self.name, code, detail)

    def _serve(self, name: str, env: Any, payload: bytes) -> None:
        port = self._by_id.get(env.port)
        if port is None:
            self._fail(env, 'ERR_UNKNOWN_PORT', f'port id {env.port}')
            return
        if wire.TYPE_CAP[name] not in self.caps:
            self._fail(env, 'ERR_UNSUPPORTED', f'{name} not negotiated')
            return
        if name not in wire.KIND[port.wire_kind][1] or \
           port.wire_dir not in _SINK:
            self._fail(env, 'ERR_UNSUPPORTED',
                       f'{name} on {port.direction} {port.kind} port')
            return
        # Every exception of the handler stops here and becomes an
        # answer; only this session's own send can take it DOWN.  A
        # LinkDown from the handler is another session's (a nested
        # request), not this one's.
        try:
            answer = self._call(name, port, env, payload)
        except RemoteError as exc:
            self._fail(env, exc.code, exc.detail)
            return
        except LinkDown as exc:
            self._fail(env, 'ERR_CLOSED', f'handler: {exc}')
            return
        except Exception as exc:  # pylint: disable=broad-except
            LOG.exception('%s: handler of port %s failed', self.name,
                          port.name)
            self._fail(env, 'ERR_INTERNAL', f'{type(exc).__name__}: {exc}')
            return
        if answer is not None:
            self.send(*answer)

    def _call(self, name: str, port: Port, env: Any,
              payload: bytes) -> Optional[Tuple[Any, bytes]]:
        # pylint: disable=too-many-branches
        pb = self.pb
        if name in ('MSG_GPIO_LEVEL', 'MSG_IRQ'):
            ev = wire.body(env, name)
            if ev.line >= port.width:
                self.stats['bad_line'] += 1
                return None
            if port.event is not None:
                port.event(ev.line, ev.level, env.vtime_ns)
            return None
        if name == 'MSG_STREAM_DATA':
            if port.event is not None:
                port.event(payload, env.vtime_ns)
            return None
        handler = port.read if name in ('MSG_MMIO_READ_REQ',
                                        'MSG_MEM_READ_REQ') else port.write
        if handler is None:
            raise UnsupportedError(f'port {port.name} serves no {name}')
        rsp = wire.make(pb, wire.RESPONSE[name], corr_id=env.corr_id,
                        port=env.port, vtime_ns=self.clock())
        data = b''
        if name == 'MSG_MMIO_READ_REQ':
            req = env.mmio_read_req
            value = handler(req.addr, req.size)
            if not isinstance(value, int) or value < 0 or \
               value >> (8 * req.size):
                raise InternalError(f'read handler returned {value!r}')
            rsp.mmio_read_rsp.value = value
        elif name == 'MSG_MMIO_WRITE_REQ':
            req = env.mmio_write_req
            handler(req.addr, req.size, req.value)
        elif name == 'MSG_MEM_READ_REQ':
            req = env.mem_read_req
            data = bytes(handler(req.addr, req.len))
            if len(data) != req.len:
                raise InternalError(f'read handler returned {len(data)} '
                                    f'bytes for {req.len}')
        else:
            handler(env.mem_write_req.addr, payload)
        return rsp, data
