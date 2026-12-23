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
on the same link.  An ``event`` handler may return the virtual time (an
int, ns) at which it applied the event (U301, D46: a pyqemu child's
port service returns the time read under the BQL); the session times
the event's lateness against it, else against its clock read when the
event was received.  A request handler answers ERROR by raising a
`RemoteError` subclass (e.g. `BusError`); any other exception is caught
at that boundary and answered with ``ERR_INTERNAL``, so no Python
exception leaves the link thread.

Partner lifecycle (D57, U334): the coordinator sends a bound port a
RESET notice when that port's link partner goes DOWN, reconnects or
sends RESET; the session calls the port's optional ``reset``
handler with the notice's reason (`Port`).  A notice is an event: never
answered, a handler's exception is contained, one for port 0 or an
unbound id is dropped and counted.  `notify_reset` (this side's own
RESET to the coordinator) is unchanged.

Time (U47, virtual-clock-hook.md section 6): a peer built with a
virtual-clock hook (``vclock=``, the ``_VClock`` of a pyqemu child, or
any object with its ``post_grant``, ``snapshot``, ``now``, ``wake_fd``
and ``wake_clear`` methods) offers ``time.lockstep`` and fails `start`
unless the coordinator negotiates it.  Its time adapter stamps frames
with ``vclock.now()``, holds WAITING back until the coordinator's CLAIM,
then answers CLAIM with one WAITING at the latest completed park (the
virtual time at attach on a fresh start), maps each GRANT to
``post_grant`` and announces each new park as WAITING from its own
thread (``link-<id>-time``), which blocks on the hook's wake fd.  It
counts the lateness of received port events against its virtual time
and reports it in a CLOCK before the next WAITING.  An event is
applied on receipt (D46): one stamped in this side's past is late by
the difference, one stamped in its future is applied early and is not
counted.  The reader thread serves each frame before it reads the
next, so an event received before a GRANT is applied before the grant
is posted: at a WAITING instant it is applied at ``wait_vtime``, and a
timer it arms there fires on the next resume (Q8 (a)).  A GRANT before
CLAIM, a GRANT of 0, a refused grant or a failed hook ends the session
(BYE with the reason): lockstep failures are fatal to the run.  With
``before_waiting=`` (U250) the time thread calls it once it has seen a
new park and before it sends that park's WAITING: a pyqemu child's port
service sends there what its peripherals queued before the park.  A peer
without a hook drops the time messages and never offers
``time.lockstep``.

Advisory time (U46, interconnect-protocol.md section 6,
synchronization-design.md section 2.1): a peer without a hook runs at
its own pace.  It times each received port event against its ``clock``
(an event whose ``vtime_ns`` is in this side's past is applied now, at
this side's time, and counted late; a ``vtime_ns`` of 0, an unclocked
sender's, is not timed) and, once WELCOMEd, sends a CLOCK
with its cumulative ``events_late``, ``max_lateness_ns`` and
``events_dropped`` together with each heartbeat PING (one write, so the
CLOCK shares the PING's interval and skip rule).  Its ``vtime_ns`` is
the sender's clock, from which a coordinator measures the peer's pace.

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
import select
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
    """
    One port a peer exports; see the module table for handlers.

    ``event`` (a sink's irq/gpio/stream handler) may return the virtual
    time, an int in ns, at which it applied the event (U301, D46): the
    session times the event's lateness against it (late when the
    event's ``vtime_ns`` is before it; an earlier time, a future stamp,
    is not counted).  Any other return value, None included, is ignored
    and the event is timed against the session clock read at receipt.

    ``reset`` (D57, U334), any kind and direction, is called as
    ``reset(reason)`` on the reader thread when the coordinator sends
    this port a RESET notice: the port's link partner went DOWN,
    reconnected (a new session of it bound the link again), or sent a
    RESET notice.  Its return
    value is ignored; an exception is logged and counted
    (``stats['reset_errors']``), never answered and never ends the
    session.  None (the default): the notice is counted only.  Order
    is not guaranteed across the partner's sessions: the coordinator
    sends a ``down`` notice after releasing its lock, so it may arrive
    after the next session's ``reconnect`` notice and even after that
    session's first events.  A handler should be idempotent (a flush,
    a resync) and not infer the partner's current state from the last
    reason.  A coordinator that is closing sends none.
    """
    name: str
    kind: str
    direction: str
    width: int = 0
    read: Optional[Callable[..., Any]] = None
    write: Optional[Callable[..., Any]] = None
    event: Optional[Callable[..., Any]] = None
    reset: Optional[Callable[[str], Any]] = None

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


_EVENT_TYPES = ('MSG_GPIO_LEVEL', 'MSG_IRQ', 'MSG_STREAM_DATA')
# How often the time thread rechecks the session while the hook is
# quiet; the wake fd wakes it for every state change.
_TIME_POLL_S = 0.1


def _wait_readable(fd: int, timeout: float) -> None:
    """Block until ``fd`` is readable or ``timeout`` passes (any fd
    number, as transport.py's waits)."""
    if hasattr(select, 'poll'):
        poller = select.poll()
        poller.register(fd, select.POLLIN)
        poller.poll(int(timeout * 1000))
    else:   # pragma: no cover  (no poll: Windows)
        select.select([fd], [], [], timeout)


class _TimeAdapter:
    """
    The peer side of lockstep (virtual-clock-hook.md section 6): CLAIM,
    GRANT and WAITING over a virtual-clock hook.  The reader thread
    calls `claim`, `grant` and `event`; `run` is the time thread.
    ``_lock`` orders every WAITING and CLOCK this side sends and guards
    the counters; it is never held across a call that waits for the
    other end (sends are synchronous writes, released by DOWN).
    """

    # pylint: disable=too-many-instance-attributes

    @staticmethod
    def check(vclock: Any) -> None:
        """TypeError unless ``vclock`` has the hook's methods."""
        for method in ('post_grant', 'snapshot', 'now', 'wake_fd',
                       'wake_clear'):
            if not callable(getattr(vclock, method, None)):
                raise TypeError(f'vclock has no {method}()')

    def __init__(self, peer: 'PeerLink', vclock: Any,
                 before_waiting: Optional[Callable[[], None]] = None):
        self.check(vclock)
        self.peer = peer
        self.vc = vclock
        self.before_waiting = before_waiting
        self._lock = threading.Lock()
        self.claimed = False
        self.announced: Optional[Tuple[int, int]] = None  # (vtime, grants)
        self.grants_received = 0
        self.grant_ledger_ns = 0
        self.waiting_sent = 0
        self.clock_sent = 0
        self.events = 0
        self.events_late = 0
        self.max_lateness_ns = 0
        self.failure: Optional[str] = None
        self._reported = (0, 0, 0)
        self.thread = threading.Thread(target=self.run, daemon=True,
                                       name=f'link-{peer.name}-time')

    # -- reader thread ----------------------------------------------------

    def claim(self) -> None:
        """CLAIM: announce the latest completed park (or the attach
        instant, which is the horizon until the first GRANT)."""
        with self._lock:
            if self.claimed:
                self.peer.stats['time_dropped'] += 1
                return
            snap = self.vc.snapshot()
            if snap['state'] in ('failed', 'detached'):
                self._fail(f'claimed with the hook {snap["state"]}: '
                           f'{snap["fail_reason"]}')
            self.claimed = True
            if snap['waits']:
                key = (snap['wait_vtime_ns'], snap['wait_grants'])
            else:
                key = (snap['claim_vtime_ns'], snap['grants'])
            self._announce(key)

    def grant(self, advance_ns: int) -> None:
        """GRANT: post it to the hook (in arrival order)."""
        with self._lock:
            if not self.claimed:
                self._fail('GRANT before CLAIM')
            if advance_ns <= 0:
                self._fail('GRANT of 0 ns')
            if not self.vc.post_grant(advance_ns):
                snap = self.vc.snapshot()
                if snap['state'] == 'detached':
                    self.peer.stats['time_dropped'] += 1
                    return
                self._fail(f'grant of {advance_ns} ns refused by the hook '
                           f'({snap["state"]}: {snap["fail_reason"]})')
            self.grants_received += 1
            self.grant_ledger_ns += advance_ns

    def event(self, vtime_ns: int, applied_ns: int) -> None:
        """A received port event stamped ``vtime_ns`` and applied at this
        side's virtual time ``applied_ns`` (U301, D46): late if the stamp
        is in the past of that instant; applied early (a future stamp)
        is not counted."""
        lateness = applied_ns - vtime_ns
        with self._lock:
            self.events += 1
            if lateness > 0:
                self.events_late += 1
                self.max_lateness_ns = max(self.max_lateness_ns, lateness)

    def _fail(self, reason: str) -> None:
        """A lockstep fault on the reader thread: BYE, then DOWN."""
        reason = f'lockstep: {reason}'
        self.failure = self.failure or reason
        self._bye(reason)
        raise LinkDown(reason)

    def _bye(self, reason: str) -> None:
        env = wire.make(self.peer.pb, 'MSG_BYE', vtime_ns=self.peer.clock())
        env.bye.reason = wire.detail(reason)
        try:
            self.peer.send(env)
        except LinkDown:
            pass

    # -- sends (under _lock) ---------------------------------------------

    def _announce(self, key: Tuple[int, int]) -> None:
        if key == self.announced:
            return
        pb = self.peer.pb
        counters = (self.events_late, self.max_lateness_ns,
                    self.peer.stats['dropped'])
        if counters != self._reported:
            clock = wire.make(pb, 'MSG_CLOCK', vtime_ns=key[0])
            clock.clock.events_late = counters[0]
            clock.clock.max_lateness_ns = counters[1]
            clock.clock.events_dropped = counters[2]
            self.peer.send(clock)
            self._reported = counters
            self.clock_sent += 1
        env = wire.make(pb, 'MSG_WAITING', vtime_ns=key[0])
        env.waiting.vtime_ns = key[0]
        self.peer.send(env)
        self.announced = key
        self.waiting_sent += 1

    # -- the time thread --------------------------------------------------

    def run(self) -> None:
        peer = self.peer
        try:
            fd = self.vc.wake_fd()
            while not peer.is_down:
                _wait_readable(fd, _TIME_POLL_S)
                self.vc.wake_clear()
                snap = self.vc.snapshot()
                if snap['state'] == 'detached':
                    return
                if snap['state'] == 'failed':
                    reason = (f'lockstep: virtual-clock hook failed: '
                              f'{snap["fail_reason"]}')
                    self.failure = self.failure or reason
                    peer.bye(reason)
                    return
                with self._lock:
                    key = None
                    if self.claimed and snap['state'] == 'waiting' and \
                       snap['waits'] and \
                       snap['wait_grants'] == self.grants_received:
                        key = (snap['wait_vtime_ns'], snap['wait_grants'])
                    if key == self.announced:
                        key = None
                if key is None:
                    continue
                if self.before_waiting is not None:
                    # U250: after the snapshot saw this park, outside
                    # _lock (it may wait for other link threads): what
                    # was queued before the park goes out first
                    self.before_waiting()
                with self._lock:
                    if key[1] == self.grants_received:
                        self._announce(key)
        except LinkDown:
            return
        except Exception as exc:  # pylint: disable=broad-except
            LOG.exception('%s: time thread failed', peer.name)
            peer.close(f'lockstep: time thread failed: {exc!r}')

    def status(self) -> Dict[str, Any]:
        snap = self.vc.snapshot()
        with self._lock:
            return {
                'claimed': self.claimed,
                'quantum_ns': self.peer.quantum_ns,
                'state': snap['state'],
                'waiting': snap['state'] == 'waiting',
                'grants_received': self.grants_received,
                'grant_ledger_ns': self.grant_ledger_ns,
                'grants_applied': snap['grants'],
                'applied_ledger_ns': snap['ledger_ns'],
                'virtual_ns': self.vc.now(),
                'claim_vtime_ns': snap['claim_vtime_ns'],
                'horizon_ns': snap['horizon_ns'],
                'wait_vtime_ns': snap['wait_vtime_ns'],
                'waits': snap['waits'],
                'parks': snap['parks'],
                'shift': snap['shift'],
                'waiting_sent': self.waiting_sent,
                'clock_sent': self.clock_sent,
                'events': self.events,
                'events_late': self.events_late,
                'max_lateness_ns': self.max_lateness_ns,
                'events_dropped': self.peer.stats['dropped'],
                'fail_reason': snap['fail_reason'],
                'failure': self.failure,
            }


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
    :param vclock: a virtual-clock hook: the peer takes part in lockstep
        (see the module docstring); its ``now`` is the default clock.
    :param on_down: called as ``on_down(reason)`` when the session goes
        DOWN, on the thread that saw it.
    :param before_waiting: with ``vclock``: called without arguments on
        the time thread after it saw a new park and before it sends the
        park's WAITING (U250).  It may block (the WAITING waits); it
        must not raise (the session then closes), and must not wait for
        the reader thread.  The CLAIM's first WAITING, sent by the
        reader thread, does not call it.
    """

    # pylint: disable=too-many-instance-attributes

    def __init__(self, transport: Transport, peer_id: str,
                 ports: Iterable[Port] = (), *, kind: str = 'python',
                 auth: Tuple[str, bytes] = ('none', b''),
                 caps: Optional[Dict[str, int]] = None,
                 major: int = wire.MAJOR, minor: int = wire.MINOR,
                 pb: Any = None,
                 default_deadline_ms: int = DEFAULT_DEADLINE_MS,
                 clock: Optional[Callable[[], int]] = None,
                 heartbeat_ms: int = DEFAULT_HEARTBEAT_MS,
                 heartbeat_misses: int = DEFAULT_HEARTBEAT_MISSES,
                 vclock: Any = None,
                 on_down: Optional[Callable[[str], None]] = None,
                 before_waiting: Optional[Callable[[], None]] = None):
        # pylint: disable=too-many-locals
        if before_waiting is not None and (vclock is None or
                                           not callable(before_waiting)):
            raise TypeError('before_waiting needs a vclock and a callable')
        if vclock is not None:
            _TimeAdapter.check(vclock)
            if clock is None:
                clock = vclock.now
        super().__init__(pb or schema.load(), transport, peer_id,
                         default_deadline_ms, clock,
                         heartbeat_ms=heartbeat_ms,
                         heartbeat_misses=heartbeat_misses)
        self.peer_id = peer_id
        self._time: Optional[_TimeAdapter] = None
        # advisory time (no vclock): received-event lateness counters
        # (events, events_late, max_lateness_ns) under _adv_lock
        self._adv_lock = threading.Lock()
        self._adv = (0, 0, 0)
        if vclock is not None:
            if caps is not None and 'time.lockstep' not in caps:
                raise ValueError('a peer with a vclock offers time.lockstep')
            self._time = _TimeAdapter(self, vclock, before_waiting)
            self._threads.append(self._time.thread)
            if caps is None:
                caps = dict(wire.CAPS, **wire.TIME_CAPS)
        if on_down is not None:
            self._down_hooks.append(on_down)
        self.quantum_ns = 0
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
        if self._time is not None:
            raise LinkError(f'{self.name}: a lockstep session does not '
                            f'reconnect; its run failed at DOWN')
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
        """Send the RESET notice: this side's port state was reset (the
        coordinator passes it on to the link partners' ``reset``
        handlers, D57)."""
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

    def _req(self, name: str, port: Port, vtime_ns: Optional[int] = None,
             **fields: Any) -> Any:
        env = wire.make(self.pb, name, port=self.bound[port.name],
                        vtime_ns=self.clock() if vtime_ns is None
                        else vtime_ns)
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

    def set_level(self, port: str, line: int, level: bool,
                  vtime_ns: Optional[int] = None) -> None:
        """
        Send a GPIO_LEVEL or IRQ event (by the port's kind), stamped with
        ``vtime_ns`` (U217: the virtual time at which a queued event was
        made, a uint64), or with the clock now when it is None.
        """
        p = self._out(port, wire.LINE_KINDS)
        if not 0 <= line < p.width:
            raise ValueError(f'line {line} of a {p.width}-line port')
        if vtime_ns is not None and (isinstance(vtime_ns, bool) or
                                     not isinstance(vtime_ns, int) or
                                     not 0 <= vtime_ns < 1 << 64):
            raise ValueError(f'vtime_ns {vtime_ns!r} is not a uint64')
        name = 'MSG_GPIO_LEVEL' if p.wire_kind == 'PORT_GPIO' else 'MSG_IRQ'
        self.send(self._req(name, p, vtime_ns, line=line,
                            level=bool(level)))

    def stream_send(self, port: str, data: bytes,
                    vtime_ns: Optional[int] = None) -> None:
        """
        Send STREAM_DATA.  A UART byte stream is split into events of at
        most `wire.MAX_STREAM_CHUNK` bytes; a CAN or Ethernet frame is
        one event and must fit that cap (`ValueError` otherwise).

        ``vtime_ns`` (D48) stamps the events: None (the default) stamps
        each with this side's clock read when it is sent; an explicit
        value, a uint64 (`ValueError` otherwise, as `set_level`), is a
        time to forward, such as the originator's stamp of a frame a
        switch peer relays (P1, switch.py).  Every event of a split UART
        stream carries that same stamp: the bytes were made at one time.
        """
        p = self._out(port, ('PORT_UART', 'PORT_CAN', 'PORT_ETH'))
        if vtime_ns is not None and (isinstance(vtime_ns, bool) or
                                     not isinstance(vtime_ns, int) or
                                     not 0 <= vtime_ns < 1 << 64):
            raise ValueError(f'vtime_ns {vtime_ns!r} is not a uint64')
        data = bytes(data)
        if not data:
            raise ValueError('empty stream data')
        if p.wire_kind != 'PORT_UART' and len(data) > wire.MAX_STREAM_CHUNK:
            raise ValueError(f'{p.kind} frame of {len(data)} bytes over '
                             f'{wire.MAX_STREAM_CHUNK}')
        for off in range(0, len(data), wire.MAX_STREAM_CHUNK):
            self.send(self._req('MSG_STREAM_DATA', p, vtime_ns),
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
            elif name == 'MSG_RESET':
                self._reset_notice(env)
            elif name in wire.TIME_TYPES:
                self._time_message(name, env)
            elif name in wire.TYPE_CAP:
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
        if self._time is not None and 'time.lockstep' not in caps:
            raise LinkDown('lockstep: the coordinator did not negotiate '
                           'time.lockstep')
        self.version = (welcome.major, welcome.minor)
        self.session_id = welcome.session_id
        self.quantum_ns = welcome.quantum_ns
        self.caps = caps
        self.bound = bound
        self._by_id = by_id
        self._arm()
        self._welcome.set()

    def _time_message(self, name: str, env: Any) -> None:
        adapter = self._time
        if adapter is None or 'time.lockstep' not in self.caps or \
           name not in ('MSG_CLAIM', 'MSG_GRANT'):
            # a peer without a hook, or WAITING/CLOCK, which only the
            # coordinator receives
            self.stats['time_dropped'] += 1
            return
        if name == 'MSG_CLAIM':
            adapter.claim()
        else:
            adapter.grant(env.grant.advance_ns)

    def time_status(self) -> Optional[Dict[str, Any]]:
        """
        The lockstep state of this side (U47; synchronization-design.md
        section 6), or None without a vclock: ``claimed``,
        ``quantum_ns`` (from WELCOME), the hook's ``state``, ``waiting``,
        ``grants_received``/``grant_ledger_ns`` (posted to the hook) and
        ``grants_applied``/``applied_ledger_ns`` (applied by it),
        ``virtual_ns``, ``claim_vtime_ns``, ``horizon_ns``,
        ``wait_vtime_ns``, ``waits`` and ``parks`` (distinct and all
        completed parks), ``shift``, ``waiting_sent``, ``clock_sent``,
        the received-event counters ``events``, ``events_late``,
        ``max_lateness_ns`` and ``events_dropped``, the hook's
        ``fail_reason`` and the adapter's ``failure`` (why it ended the
        session), or None.
        """
        return None if self._time is None else self._time.status()

    # -- advisory time (no vclock) ----------------------------------------

    def _advisory_event(self, vtime_ns: int, applied_ns: int) -> None:
        """A received port event, applied at this side's time
        ``applied_ns``: late if its stamp is in the past of that instant
        (a future stamp is applied early, not counted; D46).  A stamp of
        0 is an unclocked sender's (a plain PeerLink's default clock):
        counted, never timed."""
        lateness = applied_ns - vtime_ns if vtime_ns > 0 else 0
        with self._adv_lock:
            events, late, worst = self._adv
            if lateness > 0:
                late += 1
                worst = max(worst, lateness)
            self._adv = (events + 1, late, worst)

    def _ping(self, blocking: bool = False) -> None:
        """The heartbeat; an advisory peer adds its CLOCK to the PING's
        write (a lockstep peer reports its CLOCK before each WAITING)."""
        if self._time is not None:
            super()._ping(blocking)
            return
        pb = self.pb
        corr = self._alloc_corr()
        vtime = self.clock()
        ping = wire.make(pb, 'MSG_PING', corr_id=corr, vtime_ns=vtime)
        ping.ping.nonce = corr
        with self._adv_lock:
            _, late, worst = self._adv
        clock = wire.make(pb, 'MSG_CLOCK', vtime_ns=vtime)
        clock.clock.events_late = late
        clock.clock.max_lateness_ns = worst
        clock.clock.events_dropped = self.stats['dropped']
        if self.send_frames([(ping, b''), (clock, b'')], blocking=blocking):
            self.stats['ping'] += 1
        else:
            self.stats['ping_skipped'] += 1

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

    def _reset_notice(self, env: Any) -> None:
        """
        A RESET notice from the coordinator (D57, U334): the link partner
        of the bound port ``env.port`` went DOWN, reconnected or reset.
        RESET is an event: nothing is answered.  A notice for port 0 (no
        session-level meaning is defined from the coordinator) or for an
        id that is not bound is dropped and counted (``stats['dropped']``,
        as an unroutable event).  Otherwise it is counted
        (``stats['reset']``) and passed to the port's ``reset`` handler,
        whose exceptions stop here.
        """
        port = self._by_id.get(env.port) if env.port else None
        if port is None:
            self._fail(env, 'ERR_UNKNOWN_PORT',
                       f'RESET notice for port id {env.port}')
            return
        self.stats['reset'] += 1
        if port.reset is None:
            return
        try:
            port.reset(env.reset.reason)
        except Exception:  # pylint: disable=broad-except
            # a LinkDown too: another session's (as in _serve), not this
            self.stats['reset_errors'] += 1
            LOG.exception('%s: reset handler of port %s failed', self.name,
                          port.name)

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
        event = name in _EVENT_TYPES
        # an event is timed when it was applied (U301, D46): at the time
        # its handler returns, else at its receipt (this clock read)
        received = 0
        if event:
            received = self._time.vc.now() if self._time is not None \
                else self.clock()
        fault: Optional[Tuple[str, str]] = None
        answer: Any = None
        # Every exception of the handler stops here and becomes an
        # answer; only this session's own send can take it DOWN.  A
        # LinkDown from the handler is another session's (a nested
        # request), not this one's.
        try:
            answer = self._call(name, port, env, payload)
        except RemoteError as exc:
            fault = (exc.code, exc.detail)
        except LinkDown as exc:
            fault = ('ERR_CLOSED', f'handler: {exc}')
        except Exception as exc:  # pylint: disable=broad-except
            LOG.exception('%s: handler of port %s failed', self.name,
                          port.name)
            fault = ('ERR_INTERNAL', f'{type(exc).__name__}: {exc}')
        if event:
            applied = received
            if isinstance(answer, int) and not isinstance(answer, bool) \
               and 0 <= answer < 1 << 64:
                applied = answer
            answer = None
            if self._time is not None:
                self._time.event(env.vtime_ns, applied)
            else:
                self._advisory_event(env.vtime_ns, applied)
        if fault is not None:
            self._fail(env, *fault)
        elif answer is not None:
            self.send(*answer)

    def _call(self, name: str, port: Port, env: Any, payload: bytes) -> Any:
        """A request's answer (response, payload), or an event handler's
        result (its application time, or None)."""
        # pylint: disable=too-many-branches
        pb = self.pb
        if name in ('MSG_GPIO_LEVEL', 'MSG_IRQ'):
            ev = wire.body(env, name)
            if ev.line >= port.width:
                self.stats['bad_line'] += 1
                return None
            if port.event is not None:
                return port.event(ev.line, ev.level, env.vtime_ns)
            return None
        if name == 'MSG_STREAM_DATA':
            if port.event is not None:
                return port.event(payload, env.vtime_ns)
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
