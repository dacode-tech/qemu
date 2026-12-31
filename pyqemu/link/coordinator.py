# SPDX-License-Identifier: GPL-2.0-or-later
"""
The coordinator of topology v0: a star of sessions with relayed data.

Every peer has exactly one session, to the coordinator (section 7 of
interconnect-protocol.md).  The composition names point-to-point links
between ports of peers (`Coordinator.connect`); the coordinator binds
the linked ports at each peer's WELCOME and routes their traffic,
rewriting the port id and the ``corr_id`` per session.  It also owns
authentication and the handshake, and, with a ``clock_synchronized``
`pyqemu.sync.SyncPolicy`, it is the single time master (U47, below).

Relay rules:

- A request from a port goes to the linked port of the other peer with
  a fresh ``corr_id`` of that session and the remaining deadline; its
  RSP or ERROR comes back with the original ``corr_id`` and port id.
- An event (GPIO_LEVEL, IRQ, STREAM_DATA) is forwarded as is, with the
  originator's ``vtime_ns`` (except a lockstep Ethernet segment's copy,
  rebased onto the receiver's timeline; below).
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

Partner lifecycle notices (D57, U334): when an admitted peer's session
goes DOWN, when a new session of a peer binds a port an earlier session
of it bound (a reconnect; a first attach sends none, its partner holds
no state of it) and when a peer sends a RESET notice, the coordinator
sends MSG_RESET to the link partner of each of that peer's bound
point-to-point ports.  The notice goes to the partner's bound port
(``Envelope.port`` is the recipient's port id), stamped with the
coordinator's clock, with a bounded ``reason`` naming the event
(``partner <peer>/<port> down: <reason>``, ``... reconnect: new
session <id>``, ``... reset: <reason>``); `PeerLink`
passes it to that port's ``reset`` handler (a switch peer flushes the
port's MAC entries).  Only a partner that is WELCOMEd, not DOWN and has
the linked port bound gets one; segment ports are flushed by their
segment instead (below) and get none.  Targets are collected under the
coordinator's lock and sent without it, as events: a partner over
``max_queue_bytes`` or DOWN gets none (``stats['reset_dropped']``;
``stats['reset_sent']`` counts the others), and neither side's session
is taken down for it; once `close` started none is sent (every
session gets BYE).  A ``reconnect`` notice is queued before the new
session's WELCOME and a ``reset`` notice before the next frame of its
sender is read, so neither can overtake that session's traffic; a
``down`` notice is sent after the lock is released and may reach the
partner after a following session's first frames (a flush is
idempotent: at worst an entry learnt from the new session is relearnt
after one flood).  A peer's own RESET is unchanged: it is a notice to
the coordinator (``on_reset``), never an error.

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

Time master (U47; interconnect-protocol.md section 6,
synchronization-design.md sections 2.2, 6, 7 and 9.1).  With
``sync=SyncPolicy()`` (``clock_synchronized``) the coordinator offers
``time.lockstep`` and sends the applied quantum in WELCOME.  The
participants are the peers named by `Coordinator.declare` (a link of
`Coordinator.connect` does not declare: a port peer such as a test stub
need not take part in time).  The first admission (or the
first `Machine.spawn` with ``link=``) freezes the declarations and
resolves the policy (reference frequency, quantum).  A declared peer
must negotiate ``time.lockstep`` (else REFUSE ``ERR_UNSUPPORTED`` and
the run fails); an undeclared peer is admitted but never claimed.

- CLAIM follows each participant's WELCOME; the peer answers with
  WAITING at the instant it stands at, which becomes its base.  The
  claim gate passes once every participant is WAITING; the first GRANT
  comes only then.  Its deadline (D34, signed 2026-12-18) is
  ``claim_timeout_ms`` from the start of the first `run_until`, for
  every declared peer whether it attached or not; declaring and
  launching peers before that costs nothing.  A free-running
  coordinator (``time_limit_ns=None``) that is never given a
  `run_until` has no gate deadline.
- Each round grants every participant the same ``advance_ns`` (the
  quantum; a last partial grant up to a `run_until` target) and waits
  for every WAITING.  A WAITING must lie at ``base + ledger`` within one
  instruction (``2^shift`` ns: the shift `Machine.spawn` chose, else the
  maximum 1024 ns); one at an earlier grant boundary of the ledger is an
  intermediate park; anything else fails the run (the ledger
  invariant).  A CLOCK whose ``max_lateness_ns`` exceeds the quantum
  plus that tolerance fails it too (a late event).
- Any participant's session DOWN (including a BYE from a peer whose hook
  failed) and a missed claim gate fail the run: the coordinator sends
  BYE to every participant, which stops its machine, records the reason
  (`time_status`), calls ``on_fail(reason)`` and raises `LockstepError`
  from `run_until`.  `close` ends the run without a failure.
- ``time_limit_ns`` holds the grants at a master virtual time (None:
  free running); `run_until` raises it and waits for the barrier there.
- `time_status` reports the pace and skew data of sections 6 and 9.1.

Performance mode (U46; synchronization-design.md sections 2.1, 5.3, 6
and 14).  With ``sync=SyncPolicy("performance")`` there is no barrier:
the coordinator does not offer ``time.lockstep`` (a ``caps=`` that does
is refused), sends no CLAIM, GRANT or WAITING, WELCOMEs with quantum 0,
refuses `declare` and `run_until`, and never fails a run.  Every
admitted peer is an observed instance:

- Its advisory CLOCK heartbeats (peer.py) are recorded with their
  envelope ``vtime_ns`` and this process's monotonic receive time; a
  CLOCK stamped 0 (an unclocked sender) gives counters but no pace
  point.  The pace window of a session runs from its first to its
  latest clocked CLOCK: ``virtual_to_host_ratio`` is the virtual ns the
  peer reported over that window divided by the host ns between the
  two receipts, None before two of them; ``effective_hz`` is that ratio
  times the reference frequency (``reference_hz``, else 1 GHz), as in
  lockstep.  The composition's values are those of the slowest
  attached peer (a detached peer's old window is not counted).
- Skew is report-only and measured between peers, not against the
  coordinator, which has no timeline in this mode: at each CLOCK the
  coordinator estimates every attached peer's virtual time at that
  instant (its latest report moved on at its measured pace; a peer
  without a pace yet is left out) and records the spread; a peer's
  ``skew_ns`` is its lead over the slowest peer.  A WARNING (Python
  ``logging``) is logged when a peer's cumulative ``max_lateness_ns``
  first exceeds ``max_skew_ns`` and again each time it at least
  doubles, and when the spread first exceeds the threshold (again only
  after it fell back to or below it).
- A link DOWN is advisory: the session's ports are detached
  (``ERR_CLOSED`` for requests to it), the others keep running and
  `time_status` reports the peer with ``attached`` False and its
  ``down_reason``.  A new session of the peer id starts a new window.
- `Machine.spawn` registers each peer's pacing source (``pacing``,
  ``icount``, ``icount_shift`` from `pyqemu.sync.icount_pacing`) on the
  session it attaches for the child, which also means the policy's RTC
  was applied (``rtc_s``); any other session, also of the same peer id,
  reports None there.

A plain peer (no vclock) sends its CLOCK heartbeats to a lockstep
coordinator too: an undeclared one is reported under `time_status`
``others``; a coordinator without a policy counts them in the
session's ``stats['clock']``.

Ethernet segments (U326, D47 stage 1; pyqemu-vswitch.md, P2): besides
point-to-point links, the composition may attach several peers' ``eth``
ports to one `EthSegment` (`Coordinator.add_segment`), a learning
switch medium inside the coordinator over the forwarding core of
switch.py.  The wire does not change: each peer still sees one
point-to-point ``eth`` port, whose partner happens to be the segment.

- Without a policy or in performance mode a frame is forwarded on
  receipt, on the source session's reader thread, and the MAC table
  ages on host time.
- With a ``clock_synchronized`` policy (D-strict; D47 and its
  clarification) a frame is buffered and forwarded at the next barrier
  (every participant WAITING), before any GRANT of the next round is
  queued, in the order of ``(stamp, segment attach index, arrival)``.
  The stamp is the frame's ``vtime_ns`` on the master timeline (minus
  its claimed participant's base), clamped to the granted quantum
  ``[last barrier, master time]``; a frame of a peer that is not a
  participant gets the master time of the last barrier.  Learning
  happens there, in that order, so flood and unicast decisions do not
  depend on which reader thread ran first; the MAC table ages on that
  virtual time.  A copy for a participant is rebased onto its
  timeline (``its base + stamp``), one for a peer that is not a
  participant carries the stamp itself.  A frame stamped in quantum k
  thus reaches its targets at barrier k, before GRANT k+1, at most one
  quantum late whatever the peers' bases (the bound of section 6).
  `run_until` returns only once the barrier's frames are sent.  Each
  port may hold its fair share of the buffer (``max_buffer_frames``
  and ``max_buffer_bytes`` over the number of segment ports); past it,
  or past the totals, a frame is dropped and counted
  (``dropped_buffer``).  When the run fails or closes, what is held is
  dropped and counted (``discarded``), and so is any frame received
  after it: nothing is held once the run is over.
- Without a policy or in performance mode nothing is rebased: a copy
  keeps the originator's ``vtime_ns`` (section 7's relay rule).
- Each copy is checked against its target's send queue like any relayed
  event: over ``max_queue_bytes`` it is dropped and counted (the
  target's ``stats['backpressure']`` and the segment port's ``dropped``
  or ``dropped_flood``); an event never draws an ERROR.
- A segment port's MAC entries are flushed when its peer's session goes
  DOWN, when a new session of the peer binds it and on a RESET notice;
  a held frame of a port that went down by the barrier is dropped and
  counted (``dropped_down``).

`EthSegment`, `Coordinator.add_segment` and `Coordinator.segment` are
public API (U326, D50) and exported from `pyqemu.link`.

Uplink (U328, D47; pyqemu-vswitch.md section 2.6): off by default, an
Ethernet segment may get at most one host-network uplink
(`EthSegment.attach_uplink`, `pyqemu.link.uplink`), a segment port
whose far side is a guest-less QEMU child that owns the host backend
(``tap``/``bridge`` on Linux, ``vmnet-*`` on macOS, ``user`` only on
request) and joins it by a hub to a ``stream`` netdev facing the
segment.  The switch needs no privilege; the host exposure and the
privilege are the backend's.  Frames from the host go through the
forwarding core like any port's and are stamped on arrival (under
lockstep the master time of the last barrier, as for a peer that is not
a participant); a copy for the uplink is queued to the child, dropped
and counted when its queue is full.  A run with an uplink is not
repeatable (`EthSegment.status` ``repeatable``).  `close` stops the
child.  `EthSegment.attach_uplink` and the ``repeatable`` status key are
public API on the exported `EthSegment` (U328, D93); the
`pyqemu.link.uplink` names are public in that module and kept out of
the package's ``__all__`` for now.

CAN segments (U426, D77 O2 stage B; pyqemu-can.md, P2): the composition
may attach several peers' ``can`` ports (PORT_CAN, ``port.stream``) to
one `CanSegment` (`Coordinator.add_can_segment`), a broadcast medium in
the coordinator, and at most one Linux SocketCAN bridge per interface
name (`CanSegment.attach_socketcan`, `pyqemu.link.can`).  Each
STREAM_DATA carries one 72-byte CAN frame (D77 O3, `pyqemu.link.can`);
a payload that breaks the frame rules is ``ERR_MALFORMED`` (an event:
dropped and counted, ``malformed``).  A frame goes to every other port
and bridge of the segment, never back to its source (QEMU's CAN bus
does not loop back either).  Timing, ordering, bounds and backpressure
are those of the Ethernet segment above: on receipt without a policy or
in performance mode; under lockstep buffered to the next barrier in
``(stamp, port index, arrival)`` order, with a bridge's frames stamped
at the master time of the last barrier, as for a peer that is not a
participant.  A bridge's frames are forwarded whatever the guests' run
state (D77 O9).  `close` closes every bridge.  Segment names are one
name space for both kinds.

The coordinator's state is per instance; nothing is module-global, so
several coordinators can run in one process.
"""

# Session and Coordinator are one unit: the session calls back into the
# coordinator's routing and the coordinator drives the session's
# endpoint internals.
# pylint: disable=protected-access

import collections
import logging
import secrets
import threading
import time
from typing import (Any, Callable, Deque, Dict, List, NamedTuple, Optional,
                    Set, Tuple)

from . import can as canframe
from . import schema, switch, wire
from . import uplink as uplinkmod
from .endpoint import (DEFAULT_DEADLINE_MS, DEFAULT_HEARTBEAT_MISSES,
                       DEFAULT_HEARTBEAT_MS, Endpoint, check_heartbeat,
                       monotonic_deadline)
from .errors import (LinkDown, LinkError, LinkTimeout, LockstepError,
                     OversizeFrame, TlsError)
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


# The WAITING tolerance when a participant's icount shift is unknown:
# 2^MAX_ICOUNT_SHIFT ns (accel/tcg/icount-common.c).
_MAX_ROUNDING_NS = 1 << 10
# Barrier latencies kept for the percentiles of time_status().
_LATENCY_WINDOW = 65536
_HISTORY = 100000


def _percentile(values: List[int], frac: float) -> Optional[int]:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(frac * len(ordered)))]


# Omitted cores= in declare(): keep a previously declared count for an
# existing peer, default 1 for a new one (D75).
_CORES_UNSET = object()


def _check_cores(value: Any, peer_id: str) -> int:
    """A peer's core count: a positive int, bool rejected (D75)."""
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f'cores {value!r} of {peer_id}')
    return value


class _Participant:  # pylint: disable=too-few-public-methods
    """A declared lockstep peer, as the time master sees it."""

    # pylint: disable=too-many-instance-attributes

    def __init__(self, peer_id: str, cpu_hz: Optional[int], cores: int = 1):
        self.peer_id = peer_id
        self.cpu_hz = cpu_hz
        self.cores = cores
        self.shift: Optional[int] = None
        self.session: Optional['Session'] = None
        self.attached = False
        self.claimed = False
        self.base: Optional[int] = None     # vtime of the first WAITING
        self.waiting = False
        self.grants = 0
        self.ledger = 0
        self.pending: Deque[int] = collections.deque()  # ledgers unconfirmed
        self.last_vtime: Optional[int] = None
        self.intermediate = 0
        self.wait_since: Optional[float] = None
        self.wait_host_ns = 0
        self.skew_max = 0
        self.skew_sum = 0
        self.skew_count = 0
        self.clock = (0, 0, 0)  # events_late, max_lateness_ns, dropped
        self.history: Deque[Tuple[int, int]] = collections.deque(
            maxlen=_HISTORY)

    @property
    def total_hz(self) -> Optional[int]:
        """The declared total peer rate, ``cpu_hz * cores`` (D75), or
        None when no core clock was declared."""
        return None if self.cpu_hz is None else self.cpu_hz * self.cores

    @property
    def rounding(self) -> int:
        return _MAX_ROUNDING_NS if self.shift is None else 1 << self.shift


class _Observed:  # pylint: disable=too-few-public-methods
    """One session of a performance-mode peer, as its CLOCKs show it."""

    # pylint: disable=too-many-instance-attributes

    def __init__(self, sess: 'Session'):
        self.session = sess
        # what Machine.spawn launched this session with (pacing,
        # icount, icount_shift), or None: a peer it did not launch
        self.launch: Optional[Dict[str, Any]] = sess.launch
        self.attached = True
        self.down_reason: Optional[str] = None
        self.first: Optional[Tuple[float, int]] = None   # (host s, vtime)
        self.last: Optional[Tuple[float, int]] = None
        self.clocks = 0
        self.clock = (0, 0, 0)  # events_late, max_lateness_ns, dropped
        self.warned_lateness = 0
        self.skew = 0           # lead over the slowest peer, last CLOCK
        self.skew_max = 0

    def ratio(self) -> Optional[float]:
        """Virtual ns per host ns over the window, or None."""
        if self.first is None or self.last is None or \
           self.last[0] <= self.first[0]:
            return None
        return (self.last[1] - self.first[1]) / \
            ((self.last[0] - self.first[0]) * 1e9)

    def estimate(self, now: float) -> Optional[float]:
        """The peer's virtual time at host time ``now``: its latest
        report moved on at its measured pace; None without a pace (fewer
        than two clocked CLOCKs)."""
        ratio = self.ratio()
        if ratio is None or self.last is None:
            return None
        return self.last[1] + ratio * (now - self.last[0]) * 1e9


class _TimeMaster:
    """
    The coordinator as the single time master (see the module
    docstring).  ``_lock`` guards the state; nothing is sent while it is
    held (a send can take a session DOWN, whose hook re-enters here).
    """

    # pylint: disable=too-many-instance-attributes

    def __init__(self, coord: 'Coordinator', policy: Any,
                 time_limit_ns: Optional[int]):
        self.coord = coord
        self.policy = policy
        self.lockstep = bool(policy.lockstep)
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self.peers: Dict[str, _Participant] = {}
        self.applied: Optional[Dict[str, Any]] = None
        self.state = 'idle'    # claiming, running, held, failed, closed
        self.gate_passed = False
        self.master_ns = 0
        self.limit = time_limit_ns
        self.rounds = 0
        self.last_advance = 0
        self.partial_grants = 0
        self.round_start: Optional[float] = None
        self.first_grant: Optional[float] = None
        self.last_barrier: Optional[float] = None
        self.latencies: Deque[int] = collections.deque(maxlen=_LATENCY_WINDOW)
        self.latency_sum = 0
        self.latency_max = 0
        self.spread_max = 0
        self.spread_sum = 0
        self.failure: Optional[str] = None
        self.gate_timer: Optional[threading.Timer] = None
        self.claim_started: Optional[float] = None
        self.sessions_clock: Dict[str, Tuple[int, int, int]] = {}
        # performance mode (U46): the observed instances by peer id, and
        # the pacing Machine.spawn registered for them
        self.observed: Dict[str, _Observed] = {}
        self.spread_count = 0
        self.spread_over = False
        # barriers whose segment flush is still running: run_until
        # returns only once it is 0 (the last quantum's frames are out)
        self.flushing = 0

    # -- composition ------------------------------------------------------

    def declare(self, peer_id: str, cpu_hz: Optional[int],
                cores: Any = _CORES_UNSET) -> None:
        if not isinstance(peer_id, str) or not peer_id:
            raise ValueError(f'peer id {peer_id!r}')
        if cpu_hz is not None and (isinstance(cpu_hz, bool) or
                                   not isinstance(cpu_hz, int) or
                                   cpu_hz <= 0):
            raise ValueError(f'cpu_hz {cpu_hz!r} of {peer_id}')
        if cores is _CORES_UNSET:
            requested = None
        else:
            requested = _check_cores(cores, peer_id)
        with self._lock:
            known = self.peers.get(peer_id)
            if known is not None:
                same_hz = cpu_hz is None or known.cpu_hz == cpu_hz
                new_cores = known.cores if requested is None else requested
                if same_hz and known.cores == new_cores:
                    return
                if self.applied is not None:
                    raise LinkError(f'peer {peer_id}: the lockstep '
                                    f'composition is frozen (a peer was '
                                    f'launched or admitted)')
                if cpu_hz is not None and known.cpu_hz is not None and \
                   known.cpu_hz != cpu_hz:
                    raise ValueError(f'peer {peer_id} declared at '
                                     f'{known.cpu_hz} Hz already')
                if cpu_hz is not None:
                    known.cpu_hz = cpu_hz
                known.cores = new_cores
                return
            if self.applied is not None:
                raise LinkError(f'peer {peer_id}: the lockstep composition '
                                f'is frozen (a peer was launched or '
                                f'admitted)')
            self.peers[peer_id] = _Participant(
                peer_id, cpu_hz, 1 if requested is None else requested)

    def freeze(self) -> Dict[str, Any]:
        """Resolve the policy over the declarations, once."""
        with self._lock:
            if self.applied is None:
                self.applied = self.policy.resolve(
                    [p.cpu_hz for p in self.peers.values()])
            return dict(self.applied)

    def core_hz(self, peer_id: str) -> Optional[int]:
        """The declared core clock of ``peer_id``; ValueError if it is
        not declared."""
        with self._lock:
            part = self.peers.get(peer_id)
            if part is None:
                raise ValueError(f'lockstep: peer {peer_id!r} is not '
                                 f'declared (Coordinator.declare)')
            return part.cpu_hz

    def default_shift(self, peer_id: str,
                      cores: Optional[int] = None) -> int:
        """
        The default fixed icount shift of ``peer_id`` (virtual-clock-hook
        section 4, D75): from its total peer rate ``cpu_hz * cores``,
        else from the resolved reference frequency when it declared no
        core clock.  ``cores`` overrides the declared count
        (`Machine.spawn` passes the machine's effective CPU count); None
        uses the declared count.

        D75 approximation: a symmetric RR guest runs its N vCPUs at
        about 1/N of the virtual time each, so the total instruction rate
        is taken as ``cpu_hz * N``; one instruction on any vCPU advances
        global virtual time by ``2^N`` ns, so each core averages
        ``N * 2^N`` ns per instruction; before clamping to 0..10 the
        power-of-two shift is rounded to the nearest integer, off the
        total rate by up to a factor sqrt(2).
        """
        from ..sync import icount_shift_for
        if cores is not None:
            _check_cores(cores, peer_id)
        with self._lock:
            if peer_id not in self.peers:
                raise ValueError(f'lockstep: peer {peer_id!r} is not '
                                 f'declared (Coordinator.declare)')
        applied = self.freeze()
        with self._lock:
            part = self.peers[peer_id]
            if cores is None:
                cores = part.cores
            hz = part.cpu_hz
        if hz is None:
            return icount_shift_for(applied['reference_hz'])
        return icount_shift_for(hz, cores)

    def check_launch(self, peer_id: str) -> None:
        """Would `launch` accept ``peer_id``?  Changes nothing."""
        with self._lock:
            self._check_launch(peer_id)

    def _check_launch(self, peer_id: str) -> '_Participant':
        if self.state in ('failed', 'closed'):
            raise LockstepError(self.failure or 'the coordinator closed')
        part = self.peers.get(peer_id)
        if part is None:
            raise ValueError(f'lockstep: peer {peer_id!r} is not '
                             f'declared (Coordinator.declare)')
        if part.attached:
            raise ValueError(f'lockstep: peer {peer_id!r} was attached '
                             f'already')
        return part

    def launch(self, peer_id: str, shift: int,
               cores: Optional[int] = None) -> Dict[str, Any]:
        """`Machine.spawn` is about to launch ``peer_id`` with ``shift``.
        ``cores``, when given, is the machine's effective CPU count; it
        is recorded for the peer's total rate (D75) and supersedes the
        declared count.  None keeps the declared count."""
        if cores is not None:
            _check_cores(cores, peer_id)
        applied = self.freeze()
        with self._lock:
            part = self._check_launch(peer_id)
            if cores is not None:
                part.cores = cores
            part.shift = shift
        return applied

    @staticmethod
    def register_pacing(sess: 'Session', pacing: Dict[str, Any]) -> None:
        """Performance mode: `Machine.spawn` launches the peer of the
        session ``sess`` (attached, the child not started yet) with
        ``pacing`` (`pyqemu.sync.icount_pacing`) and the policy's RTC.
        The record lives on that session only, so a failed spawn or
        another session of the same peer id never reports it."""
        sess.launch = dict(pacing)

    def quantum_ns(self) -> int:
        with self._lock:
            if not self.lockstep or self.applied is None:
                return 0
            return int(self.applied['quantum_ns'])

    def stamp(self, sess: 'Session', vtime: int) -> int:
        """
        A D-strict segment's ordering stamp of an event ``sess`` sent
        stamped ``vtime`` (D47 clarification): its offset from the
        participant's base (the master timeline), clamped to the
        granted quantum ``[last barrier, master time]`` so a stamp
        outside it (a hostile or broken sender) cannot reorder past a
        barrier or move the segment's aging clock ahead; the master
        time of the last barrier for a peer that is not a claimed
        participant (not on the timeline).
        """
        with self._lock:
            low = self.barrier_ns()
            part = self._part(sess)
            if part is not None and part.base is not None:
                return min(max(vtime - part.base, low), self.master_ns)
            return low

    def stamp_host(self) -> int:
        """The D-strict stamp of an event from outside the timeline (a
        CAN segment's SocketCAN bridge): the master time of the last
        barrier, as for a peer that is not a claimed participant."""
        with self._lock:
            return self.barrier_ns()

    def base(self, sess: 'Session') -> Optional[int]:
        """The base (first WAITING) of ``sess`` if it is a claimed
        participant, else None."""
        with self._lock:
            part = self._part(sess)
            return None if part is None else part.base

    def running(self) -> bool:
        """The run neither failed nor closed."""
        with self._lock:
            return self.state not in ('failed', 'closed')

    # -- session events (reader threads) ----------------------------------

    def admit_check(self, sess: 'Session') -> Optional[Tuple[str, str,
                                                             Optional[str]]]:
        """
        Whether ``sess`` may be admitted at PORTS: None, or ``(REFUSE
        code, reason, run failure or None)``.  Changes nothing but the
        one-time freeze; `attach` commits an admission.
        """
        if not self.lockstep:
            return None
        try:
            self.freeze()
        except ValueError as exc:
            return 'ERR_CLOSED', f'lockstep: {exc}', f'policy: {exc}'
        with self._lock:
            part = self.peers.get(sess.peer_id)
            if part is None:
                return None
            if self.state in ('failed', 'closed'):
                return 'ERR_CLOSED', 'lockstep: the run is over', None
            if part.attached:
                fail = f'peer {sess.peer_id} attached a second session'
            elif 'time.lockstep' not in sess.caps:
                fail = (f'peer {sess.peer_id} did not negotiate '
                        f'time.lockstep')
            else:
                return None
        return 'ERR_UNSUPPORTED', f'lockstep: {fail}', fail

    def attach(self, sess: 'Session') -> None:
        """Commit the admission of ``sess`` (coord._lock held)."""
        with self._lock:
            if not self.lockstep:
                # performance: every admitted peer is observed; a new
                # session of a peer id starts a new pace window
                self.observed[sess.peer_id] = _Observed(sess)
                if self.state == 'idle':
                    self.state = 'running'
                return
            part = self.peers.get(sess.peer_id)
            if part is not None:
                part.attached = True
                part.session = sess

    def up(self, sess: 'Session') -> None:
        """``sess`` was WELCOMEd: CLAIM it if it is a participant."""
        with self._lock:
            part = self.peers.get(sess.peer_id)
            if not self.lockstep or part is None or part.claimed or \
               part.session is not sess or \
               self.state in ('failed', 'closed'):
                return
            part.claimed = True
            if self.state == 'idle':
                self.state = 'claiming'
            vtime = self.master_ns
        env = wire.make(sess.pb, 'MSG_CLAIM', vtime_ns=vtime)
        try:
            sess.send(env)
        except LinkDown:
            pass    # its DOWN hook fails the run

    def _start_gate(self) -> None:
        """
        D34 (signed 2026-12-18): the claim gate's deadline starts with
        the first `run_until` (the barrier loop), once; time spent
        declaring and launching peers before it does not count.  Every
        declared peer, attached or not, must be claimed and WAITING
        within ``claim_timeout_ms`` from then (``_lock`` held).
        """
        if self.gate_passed or self.gate_timer is not None:
            return
        self.claim_started = time.monotonic()
        timeout = self.policy.claim_timeout_ms / 1000
        self.gate_timer = threading.Timer(timeout, self._gate_expired)
        self.gate_timer.daemon = True
        self.gate_timer.start()

    def _gate_expired(self) -> None:
        with self._lock:
            if self.gate_passed or self.state in ('failed', 'closed'):
                return
            missing = sorted(p.peer_id for p in self.peers.values()
                             if p.base is None)
            timeout = self.policy.claim_timeout_ms
        self.fail(f'claim timeout: {", ".join(missing)} not claimed and '
                  f'WAITING within {timeout} ms')

    def _part(self, sess: 'Session') -> Optional[_Participant]:
        part = self.peers.get(sess.peer_id)
        if part is None or part.session is not sess or not part.claimed:
            return None
        return part

    def waiting(self, sess: 'Session', vtime: int) -> None:
        now = time.monotonic()
        fail = None
        with self._lock:
            part = self._part(sess)
            if part is None or self.state in ('failed', 'closed'):
                sess.stats['time_dropped'] += 1
                return
            sess.stats['waiting'] += 1
            part.last_vtime = vtime
            part.history.append((part.grants, vtime))
            if part.base is None:
                part.base = vtime
                part.waiting = True
                part.wait_since = now
                if all(p.base is not None for p in self.peers.values()):
                    self.gate_passed = True
                    self.state = 'running'
                    if self.gate_timer is not None:
                        self.gate_timer.cancel()
            else:
                fail = self._check(part, vtime, now)
            # a barrier: every participant stands WAITING (before
            # _round takes them out of it); the master time is its time
            barrier = fail is None and self.gate_passed and \
                all(p.waiting for p in self.peers.values())
            barrier_ns = self.master_ns
            if barrier:
                self.flushing += 1
            grants = None if fail else self._round(now)
        if fail is not None:
            self.fail(fail)
            return
        if barrier:
            # D-strict segments forward this quantum's frames before
            # any GRANT of the next round is queued (per-target FIFO);
            # _lock is not held (a send can take a session DOWN)
            try:
                self.coord._barrier(barrier_ns)
            finally:
                with self._lock:
                    self.flushing -= 1
                    self._cond.notify_all()
        self._send_grants(grants)

    def _check(self, part: _Participant, vtime: int,
               now: float) -> Optional[str]:
        """The ledger invariant of one WAITING (``_lock`` held)."""
        assert part.base is not None
        off = vtime - part.base
        tol = part.rounding
        if part.waiting or not part.pending:
            return (f'peer {part.peer_id}: WAITING at {vtime} without an '
                    f'outstanding grant (ledger {part.ledger} ns)')
        reached = None
        for ledger in part.pending:
            if ledger <= off < ledger + tol:
                reached = ledger
        if reached is None:
            return (f'peer {part.peer_id}: WAITING at {vtime} = base + '
                    f'{off} ns breaks the ledger: expected [{part.ledger}, '
                    f'{part.ledger + tol}) ns past base {part.base}')
        while part.pending and part.pending[0] <= reached:
            part.pending.popleft()
        if part.pending:
            part.intermediate += 1      # an earlier grant boundary
            return None
        skew = off - part.ledger
        part.skew_max = max(part.skew_max, skew)
        part.skew_sum += skew
        part.skew_count += 1
        part.waiting = True
        part.wait_since = now
        return None

    def _round(self, now: float) -> Optional[List[Tuple['Session', int,
                                                        int]]]:
        """The next round's grants, if every participant waits
        (``_lock`` held)."""
        if not self.gate_passed or self.state not in ('running', 'held'):
            return None
        parts = list(self.peers.values())
        if not all(p.waiting for p in parts):
            return None
        if self.round_start is not None:
            # the previous round completed: its barrier
            latency = int((now - self.round_start) * 1e9)
            self.latencies.append(latency)
            self.latency_sum += latency
            self.latency_max = max(self.latency_max, latency)
            offs = [p.last_vtime - p.base for p in parts
                    if p.last_vtime is not None and p.base is not None]
            spread = max(offs) - min(offs) if offs else 0
            self.spread_max = max(self.spread_max, spread)
            self.spread_sum += spread
            for part in parts:
                # host time this peer stood WAITING for the others
                if part.wait_since is not None:
                    part.wait_host_ns += int((now - part.wait_since) * 1e9)
                part.wait_since = None
            self.round_start = None
            self.last_barrier = now
            self._cond.notify_all()
        assert self.applied is not None
        quantum = int(self.applied['quantum_ns'])
        advance = quantum
        if self.limit is not None:
            advance = min(quantum, self.limit - self.master_ns)
            if advance <= 0:
                if self.state != 'held':
                    self.state = 'held'
                    self._cond.notify_all()
                return None
            if advance < quantum:
                self.partial_grants += 1
        self.state = 'running'
        vtime = self.master_ns
        self.master_ns += advance
        self.last_advance = advance
        self.rounds += 1
        self.round_start = now
        if self.first_grant is None:
            self.first_grant = now
            self.last_barrier = now
        grants = []
        for part in parts:
            # the claim gate's wait (the launch of the other peers) and
            # a hold at the time limit are not a barrier's
            part.wait_since = None
            part.waiting = False
            part.grants += 1
            part.ledger += advance
            part.pending.append(part.ledger)
            assert part.session is not None
            grants.append((part.session, advance, vtime))
        return grants

    def _send_grants(self, grants: Optional[List[Tuple['Session', int,
                                                       int]]]) -> None:
        for sess, advance, vtime in grants or ():
            env = wire.make(sess.pb, 'MSG_GRANT', vtime_ns=vtime)
            env.grant.advance_ns = advance
            try:
                sess.send(env)
            except LinkDown:
                pass    # its DOWN hook fails the run

    def clock(self, sess: 'Session', env: Any) -> None:
        if not self.lockstep:
            self._observe(sess, env)
            return
        body = env.clock
        counters = (body.events_late, body.max_lateness_ns,
                    body.events_dropped)
        fail = None
        with self._lock:
            sess.stats['clock'] += 1
            self.sessions_clock[sess.peer_id] = counters
            part = self._part(sess)
            if part is not None:
                part.clock = counters
                if self.lockstep and self.applied is not None:
                    bound = int(self.applied['quantum_ns']) + part.rounding
                    if body.max_lateness_ns > bound:
                        fail = (f'peer {part.peer_id}: an event '
                                f'{body.max_lateness_ns} ns late, over the '
                                f'quantum tolerance of {bound} ns')
        if fail is not None:
            self.fail(fail)

    def _observe(self, sess: 'Session', env: Any) -> None:
        """Performance mode: record an advisory CLOCK (report only)."""
        now = time.monotonic()
        body = env.clock
        counters = (body.events_late, body.max_lateness_ns,
                    body.events_dropped)
        warnings: List[Tuple[Any, ...]] = []
        with self._lock:
            sess.stats['clock'] += 1
            self.sessions_clock[sess.peer_id] = counters
            obs = self.observed.get(sess.peer_id)
            if obs is None or obs.session is not sess:
                return
            obs.clock = counters
            # vtime_ns 0: the sender has no clock (a plain PeerLink's
            # default, or a VM that never ran): no pace point
            if env.vtime_ns > 0:
                point = (now, env.vtime_ns)
                if obs.first is None:
                    obs.first = point
                obs.last = point
            limit = self.policy.max_skew_ns
            # bounded: once past the threshold, then each time the
            # cumulative maximum at least doubles
            if limit is not None and counters[1] > limit and \
               counters[1] >= 2 * obs.warned_lateness:
                obs.warned_lateness = counters[1]
                warnings.append(('performance: peer %s: events up to %d ns '
                                 'late, over max_skew_ns %d', sess.peer_id,
                                 counters[1], limit))
            est = {pid: o.estimate(now) for pid, o in self.observed.items()
                   if o.attached}
            est = {pid: v for pid, v in est.items() if v is not None}
            if len(est) >= 2:
                low = min(est.values())
                spread = int(max(est.values()) - low)
                self.spread_max = max(self.spread_max, spread)
                self.spread_sum += spread
                self.spread_count += 1
                for pid, value in est.items():
                    peer = self.observed[pid]
                    peer.skew = int(value - low)
                    peer.skew_max = max(peer.skew_max, peer.skew)
                if limit is not None:
                    if spread > limit and not self.spread_over:
                        self.spread_over = True
                        warnings.append((
                            'performance: the peers\' virtual times are %d '
                            'ns apart, over max_skew_ns %d', spread, limit))
                    elif spread <= limit:
                        self.spread_over = False
        for args in warnings:
            LOG.warning(*args)

    def down(self, sess: 'Session', reason: str) -> None:
        with self._lock:
            if not self.lockstep:
                # advisory: the port is detached, the run continues and
                # the status reports it
                obs = self.observed.get(sess.peer_id)
                if obs is not None and obs.session is sess:
                    obs.attached = False
                    obs.down_reason = reason
                return
            part = self.peers.get(sess.peer_id)
            if part is None or part.session is not sess or \
               self.state in ('failed', 'closed') or self.coord._closed:
                return
        self.fail(f'peer {sess.peer_id} link DOWN: {reason}')

    def down_unadmitted(self, sess: 'Session', reason: str) -> None:
        """
        An authenticated session (its HELLO passed) of a declared,
        not yet attached participant went DOWN before its admission: the
        participant's link is lost, which fails the run as any lockstep
        DOWN does.  A second session refused while the participant is
        attached (``ERR_BUSY``) does not count.
        """
        with self._lock:
            part = self.peers.get(sess.peer_id)
            if not self.lockstep or part is None or part.attached or \
               self.state in ('failed', 'closed') or self.coord._closed:
                return
        self.fail(f'peer {sess.peer_id} link DOWN before its admission: '
                  f'{reason}')

    # -- run control ------------------------------------------------------

    def fail(self, reason: str) -> None:
        """Fail the run once: BYE to every participant, report."""
        with self._lock:
            if self.state in ('failed', 'closed') or self.coord._closed:
                return
            self.failure = reason
            self.state = 'failed'
            if self.gate_timer is not None:
                self.gate_timer.cancel()
            sessions = [p.session for p in self.peers.values()
                        if p.session is not None]
            self._cond.notify_all()
        LOG.error('lockstep run failed: %s', reason)
        self.coord._discard()
        for sess in sessions:
            if sess.is_down:
                continue
            env = wire.make(sess.pb, 'MSG_BYE', vtime_ns=self.master_ns)
            env.bye.reason = wire.detail(f'lockstep run failed: {reason}')
            try:
                sess.send(env)
            except LinkDown:
                pass
            sess._go_down(f'lockstep run failed: {reason}')
        if self.coord.on_fail is not None:
            try:
                self.coord.on_fail(reason)
            except Exception:  # pylint: disable=broad-except
                LOG.exception('on_fail failed')

    def close(self) -> None:
        with self._lock:
            if self.state != 'failed':
                self.state = 'closed'
            if self.gate_timer is not None:
                self.gate_timer.cancel()
            timer = self.gate_timer
            self._cond.notify_all()
        self.coord._discard()
        if timer is not None and timer is not threading.current_thread():
            timer.join(5)

    def run_until(self, target_ns: int,
                  timeout: Optional[float]) -> Dict[str, Any]:
        if isinstance(target_ns, bool) or not isinstance(target_ns, int) or \
           target_ns < 0:
            raise ValueError(f'target {target_ns!r}')
        if not self.lockstep:
            raise LinkError('run_until needs a clock_synchronized policy')
        end = None if timeout is None else time.monotonic() + timeout
        with self._lock:
            if not self.peers:
                raise LinkError('run_until(): no peer was declared '
                                '(Coordinator.declare)')
            if target_ns < self.master_ns:
                raise ValueError(f'target {target_ns} ns is before the '
                                 f'master time {self.master_ns} ns')
            if self.failure is None and self.state != 'closed':
                self._start_gate()
            self.limit = target_ns
            barrier_ns = self.master_ns
            grants = self._round(time.monotonic())
        if grants:
            # frames buffered since the last barrier (a peer that is not
            # a participant) go before the grants
            self.coord._barrier(barrier_ns)
        self._send_grants(grants)
        with self._lock:
            while True:
                if self.failure is not None:
                    raise LockstepError(self.failure)
                if self.state == 'closed':
                    raise LinkError('the coordinator closed')
                if self.gate_passed and self.master_ns == target_ns and \
                   all(p.waiting for p in self.peers.values()) and \
                   not self.flushing:
                    break
                left = None if end is None else end - time.monotonic()
                if left is not None and left <= 0:
                    raise TimeoutError(f'lockstep: master time '
                                       f'{self.master_ns} ns, not at '
                                       f'{target_ns} ns after {timeout} s '
                                       f'({self.state})')
                self._cond.wait(left)
        return self.status()

    def status(self, history: bool = False) -> Dict[str, Any]:
        # pylint: disable=too-many-locals
        if not self.lockstep:
            return self._performance_status()
        with self._lock:
            applied = dict(self.applied or {})
            parts = list(self.peers.values())
            elapsed = None
            if self.first_grant is not None and \
               self.last_barrier is not None:
                elapsed = int((self.last_barrier - self.first_grant) * 1e9)
            done = self.barrier_ns()
            ratio = None
            if elapsed:
                ratio = done / elapsed
            lat = list(self.latencies)
            count = len(lat)
            barriers = self.barriers()
            rtc = self.policy.rtc
            peers = {}
            for part in parts:
                vt = part.last_vtime
                entry = {
                    'claimed': part.claimed,
                    'waiting': part.waiting,
                    'cpu_hz': part.cpu_hz,
                    'cores': part.cores,
                    'total_hz': part.total_hz,
                    'icount_shift': part.shift,
                    'grants': part.grants,
                    'last_grant_seq': part.grants,
                    'grant_ledger_ns': part.ledger,
                    'base_vtime_ns': part.base,
                    'virtual_ns': vt,
                    'elapsed_ns': None if vt is None or part.base is None
                    else vt - part.base,
                    'skew_ns': None if vt is None or part.base is None or
                    not part.waiting else vt - part.base - part.ledger,
                    'max_skew_ns': part.skew_max,
                    'mean_skew_ns': part.skew_sum / part.skew_count
                    if part.skew_count else None,
                    'intermediate_waits': part.intermediate,
                    'wait_host_ns': part.wait_host_ns,
                    'events_late': part.clock[0],
                    'max_lateness_ns': part.clock[1],
                    'events_dropped': part.clock[2],
                    'rtc_s': None if rtc.start is None or vt is None
                    else rtc.start + vt // 1_000_000_000,
                }
                if history:
                    entry['history'] = list(part.history)
                peers[part.peer_id] = entry
            rtc_s = [e['rtc_s'] for e in peers.values()
                     if e['rtc_s'] is not None]
            others = {k: {'events_late': v[0], 'max_lateness_ns': v[1],
                          'events_dropped': v[2]}
                      for k, v in self.sessions_clock.items()
                      if k not in self.peers}
            return {
                'mode': self.policy.mode,
                'barrier_active': self.lockstep and self.gate_passed and
                self.state in ('running', 'held'),
                'state': self.state,
                'failure': self.failure,
                'requested': {
                    'quantum_ns': self.policy.quantum_ns,
                    'quantum_cycles': self.policy.quantum_cycles,
                    'reference_hz': self.policy.reference_hz,
                },
                'quantum_ns': applied.get('quantum_ns'),
                'quantum_cycles': applied.get('quantum_cycles'),
                'reference_hz': applied.get('reference_hz'),
                'reference_source': applied.get('reference_source'),
                'claim_timeout_ms': self.policy.claim_timeout_ms,
                'time_limit_ns': self.limit,
                'virtual_ns': self.master_ns,
                'barrier_virtual_ns': done,
                'rounds': self.rounds,
                'barriers': barriers,
                'partial_grants': self.partial_grants,
                'host_ns': elapsed,
                'virtual_to_host_ratio': ratio,
                'effective_hz': None if ratio is None or
                not applied else ratio * applied['reference_hz'],
                'barrier_latency_ns': {
                    'count': count,
                    'mean': self.latency_sum / barriers if barriers
                    else None,
                    'p50': _percentile(lat, 0.5),
                    'p95': _percentile(lat, 0.95),
                    'max': self.latency_max if count else None,
                },
                'skew_ns': {
                    'max': max((p.skew_max for p in parts), default=0),
                    'peer_spread_max': self.spread_max,
                    'peer_spread_mean': self.spread_sum / barriers
                    if barriers else None,
                },
                'events_late': sum(p.clock[0] for p in parts),
                'max_lateness_ns': max((p.clock[1] for p in parts),
                                       default=0),
                'events_dropped': sum(p.clock[2] for p in parts),
                'rtc': {
                    'mode': rtc.mode,
                    'start': rtc.start,
                    'spread_s': max(rtc_s) - min(rtc_s) if rtc_s else None,
                },
                'peers': peers,
                'others': others,
            }

    def _performance_status(self) -> Dict[str, Any]:
        """`status` of performance mode (module docstring)."""
        # pylint: disable=too-many-locals
        # pylint: disable=import-outside-toplevel
        from ..sync import DEFAULT_REFERENCE_HZ
        with self._lock:
            ref = self.policy.reference_hz
            source = 'configured'
            if ref is None:
                ref, source = DEFAULT_REFERENCE_HZ, 'default'
            rtc = self.policy.rtc
            peers = {}
            for pid, obs in self.observed.items():
                ratio = obs.ratio()
                base = None if obs.first is None else obs.first[1]
                vt = None if obs.last is None else obs.last[1]
                pacing = obs.launch or {}
                peers[pid] = {
                    'attached': obs.attached,
                    'down_reason': obs.down_reason,
                    'pacing': pacing.get('pacing'),
                    'icount': pacing.get('icount'),
                    'icount_shift': pacing.get('icount_shift'),
                    'base_vtime_ns': base,
                    'virtual_ns': vt,
                    'elapsed_ns': None if vt is None else vt - base,
                    'host_ns': None if ratio is None else
                    int((obs.last[0] - obs.first[0]) * 1e9),
                    'virtual_to_host_ratio': ratio,
                    'effective_hz': None if ratio is None else ratio * ref,
                    'skew_ns': None if ratio is None else obs.skew,
                    'max_skew_ns': obs.skew_max,
                    'events_late': obs.clock[0],
                    'max_lateness_ns': obs.clock[1],
                    'events_dropped': obs.clock[2],
                    # only where Machine.spawn applied the policy's RTC
                    'rtc_s': None if rtc.start is None or vt is None or
                    obs.launch is None
                    else rtc.start + vt // 1_000_000_000,
                }
            # the composition pace: the attached peers only, so a
            # detached peer's old window does not hold it
            live = [e for e in peers.values() if e['attached']]
            ratios = [e['virtual_to_host_ratio'] for e in live
                      if e['virtual_to_host_ratio'] is not None]
            hosts = [e['host_ns'] for e in live
                     if e['host_ns'] is not None]
            ratio = min(ratios) if ratios else None
            rtc_s = [e['rtc_s'] for e in peers.values()
                     if e['rtc_s'] is not None]
            others = {k: {'events_late': v[0], 'max_lateness_ns': v[1],
                          'events_dropped': v[2]}
                      for k, v in self.sessions_clock.items()
                      if k not in self.observed}
            return {
                'mode': self.policy.mode,
                'barrier_active': False,
                'state': self.state,
                'failure': None,
                'requested': {
                    'quantum_ns': self.policy.quantum_ns,
                    'quantum_cycles': self.policy.quantum_cycles,
                    'reference_hz': self.policy.reference_hz,
                },
                'quantum_ns': None,
                'quantum_cycles': None,
                'reference_hz': ref,
                'reference_source': source,
                'claim_timeout_ms': self.policy.claim_timeout_ms,
                'time_limit_ns': None,
                'virtual_ns': None,
                'barrier_virtual_ns': None,
                'rounds': 0,
                'barriers': 0,
                'partial_grants': 0,
                'host_ns': max(hosts) if hosts else None,
                'virtual_to_host_ratio': ratio,
                'effective_hz': None if ratio is None else ratio * ref,
                'barrier_latency_ns': {'count': 0, 'mean': None,
                                       'p50': None, 'p95': None,
                                       'max': None},
                'skew_ns': {
                    'max': max((o.skew_max for o in self.observed.values()),
                               default=0),
                    'peer_spread_max': self.spread_max,
                    'peer_spread_mean': self.spread_sum / self.spread_count
                    if self.spread_count else None,
                },
                'events_late': sum(e['events_late'] for e in peers.values()),
                'max_lateness_ns': max((e['max_lateness_ns']
                                        for e in peers.values()), default=0),
                'events_dropped': sum(e['events_dropped']
                                      for e in peers.values()),
                'rtc': {
                    'mode': rtc.mode,
                    'start': rtc.start,
                    'spread_s': max(rtc_s) - min(rtc_s) if rtc_s else None,
                },
                'peers': peers,
                'others': others,
            }

    def barriers(self) -> int:
        """Completed barriers: rounds whose every WAITING arrived."""
        return self.rounds - (1 if self.round_start is not None else 0)

    def barrier_ns(self) -> int:
        """The master time at the last completed barrier."""
        if self.round_start is None:
            return self.master_ns
        return self.master_ns - self.last_advance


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
        # performance mode: set by Machine.spawn before its child starts
        # (_TimeMaster.register_pacing); None for any other peer
        self.launch: Optional[Dict[str, Any]] = None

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
        welcome.welcome.quantum_ns = 0 if self.coord._time is None \
            else self.coord._time.quantum_ns()
        welcome.welcome.session_id = self.session_id
        self.state = 'up'
        self.send(welcome)
        self._arm()
        self.up.set()
        if self.coord._time is not None:
            self.coord._time.up(self)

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
        elif name in wire.TIME_TYPES:
            self._time_message(name, env)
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

    def _time_message(self, name: str, env: Any) -> None:
        master = self.coord._time
        if name == 'MSG_CLOCK' and master is not None:
            master.clock(self, env)
        elif name == 'MSG_CLOCK':
            # an advisory peer's heartbeat (U46) without a policy to
            # record it: counted, not an error
            self.stats['clock'] += 1
        elif name == 'MSG_WAITING' and master is not None and \
                'time.lockstep' in self.caps:
            master.waiting(self, env.waiting.vtime_ns)
        else:
            # CLAIM and GRANT come from the coordinator only
            self.stats['time_dropped'] += 1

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
        notice, on the session's reader thread, after the notice was
        passed on to the peer's link partners (module docstring).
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
    :param sync: a `pyqemu.sync.SyncPolicy`; ``clock_synchronized`` makes
        this coordinator the time master, ``performance`` an observer of
        its peers' advisory CLOCKs and pace (module docstring).  None: no
        time mechanism (U37/U38 behaviour; a CLOCK is only counted in
        the session's ``stats['clock']``).
    :param time_limit_ns: lockstep only: the master virtual time at
        which grants stop until `run_until`; None runs free.
    :param on_fail: called as ``on_fail(reason)`` once when the lockstep
        run fails, after every participant got its BYE.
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
                 require_token: bool = False,
                 sync: Any = None,
                 time_limit_ns: Optional[int] = None,
                 on_fail: Optional[Callable[[str], None]] = None):
        # pylint: disable=too-many-arguments,too-many-locals
        check_heartbeat(heartbeat_ms, heartbeat_misses)
        if sync is not None:
            # pylint: disable=import-outside-toplevel
            from ..sync import SyncPolicy
            if not isinstance(sync, SyncPolicy):
                raise TypeError(f'sync must be a pyqemu.sync.SyncPolicy, '
                                f'not {type(sync).__name__}')
        if time_limit_ns is not None and (
                isinstance(time_limit_ns, bool) or
                not isinstance(time_limit_ns, int) or time_limit_ns < 0):
            raise ValueError(f'time_limit_ns {time_limit_ns!r}')
        for key, value, low in (
                ('handshake_timeout_ms', handshake_timeout_ms, 1),
                ('max_relay', max_relay, 1),
                ('max_queue_bytes', max_queue_bytes, wire.MAX_FRAME + 4),
                ('max_deadline_ms', max_deadline_ms, 1)):
            if not isinstance(value, int) or value < low:
                raise ValueError(f'{key} {value!r}')
        self.pb = pb or schema.load()
        self.sync = sync
        self.on_fail = on_fail
        self._time: Optional[_TimeMaster] = None
        if sync is not None:
            self._time = _TimeMaster(self, sync, time_limit_ns)
        lockstep = sync is not None and sync.lockstep
        if sync is not None and not lockstep and caps is not None and \
           'time.lockstep' in caps:
            raise ValueError('performance: a performance-mode coordinator '
                             'does not offer time.lockstep')
        if caps is None:
            caps = dict(wire.CAPS, **wire.TIME_CAPS) if lockstep \
                else wire.CAPS
        self.caps = dict(caps)
        self.token = token
        self.default_deadline_ms = default_deadline_ms
        if clock is None and self._time is not None and lockstep:
            master = self._time
            clock = lambda: master.master_ns  # noqa: E731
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
        # the linked ports some session has bound (D57: a later session
        # binding one is a reconnect); a subset of _links, so bounded by
        # the composition; guarded by _lock
        self._was_bound: Set[PortRef] = set()
        # Ethernet (U326) and CAN (U426) segments by name, one name
        # space, and each attached port's segment and index there;
        # guarded by _lock
        self._segments: Dict[str, Any] = {}
        self._segment_ports: Dict[PortRef, Tuple[Any, int]] = {}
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
                if ref in self._links or ref in self._segment_ports:
                    raise ValueError(f'port {ref} is already linked')
                if ref[0] in self._peers:
                    raise ValueError(f'peer {ref[0]} is already attached')
            self._links[a] = b
            self._links[b] = a

    def add_segment(self, name: str, **options: Any) -> 'EthSegment':
        """
        A new Ethernet segment ``name`` (U326; public API, D50): a
        learning switch medium that several peers' ``eth`` ports
        attach to with `EthSegment.attach`.  ``options`` are those of
        `EthSegment`.
        """
        if not isinstance(name, str) or not name:
            raise ValueError(f'segment name {name!r}')
        segment = EthSegment(self, name, **options)
        with self._lock:
            if name in self._segments:
                raise ValueError(f'segment {name} exists')
            self._segments[name] = segment
        return segment

    def add_can_segment(self, name: str, **options: Any) -> 'CanSegment':
        """
        A new CAN segment ``name`` (U426, D77 O2 stage B; public API): a
        broadcast CAN medium that several peers' ``can`` ports attach
        to with `CanSegment.attach`, and optionally a Linux SocketCAN
        interface with `CanSegment.attach_socketcan`.  ``options`` are
        those of `CanSegment`.  Segment names are shared with
        `add_segment`.
        """
        if not isinstance(name, str) or not name:
            raise ValueError(f'segment name {name!r}')
        segment = CanSegment(self, name, **options)
        with self._lock:
            if self._closed:
                raise ValueError('coordinator closed')
            if name in self._segments:
                raise ValueError(f'segment {name} exists')
            self._segments[name] = segment
        return segment

    def segment(self, name: str) -> Any:
        """The segment ``name`` (an `EthSegment` or a `CanSegment`), or
        None."""
        with self._lock:
            return self._segments.get(name)

    def _attach_segment(self, segment: Any, ref: PortRef) -> int:
        """`EthSegment.attach`: register ``ref`` (_lock not held)."""
        with self._lock:
            if ref in self._links or ref in self._segment_ports:
                raise ValueError(f'port {ref} is already linked')
            if ref[0] in self._peers:
                raise ValueError(f'peer {ref[0]} is already attached')
            index = segment._add_port(ref)
            self._segment_ports[ref] = (segment, index)
            return index

    def _barrier(self, barrier_ns: int) -> None:
        """A lockstep barrier at master time ``barrier_ns``: the
        D-strict segments forward their buffered frames (no lock
        held; before the next round's GRANTs)."""
        with self._lock:
            segments = list(self._segments.values())
        for segment in segments:
            segment._flush(barrier_ns)

    def _discard(self) -> None:
        """The lockstep run failed or closed: the D-strict segments
        drop and count what they hold (no lock held)."""
        with self._lock:
            segments = list(self._segments.values())
        for segment in segments:
            segment._discard()

    def _segment_event(self, sess: Session, event: str) -> None:
        """``sess`` bound (``up``), lost (``down``) or reset
        (``reset``) its segment ports: flush their MAC entries.  Under
        _lock, so a new session's ``up`` cannot be overtaken by the old
        session's ``down`` (the segment's own lock nests inside)."""
        for decl in sess.by_id.values():
            found = self._segment_ports.get((sess.peer_id, decl.name))
            if found is not None:
                found[0]._port_event(found[1], event, decl.dir in _SINK)

    def declare(self, peer_id: str, cpu_hz: Optional[int] = None,
                cores: Any = _CORES_UNSET) -> None:
        """
        Declare a lockstep participant (U47), with its core clock in Hz
        for the reference frequency (Q2) and its default icount shift.
        ``cores`` (D75; default 1 for a new peer, omitted keeps an
        existing peer's count) is the peer's core count: the total peer
        rate is ``cpu_hz * cores`` and the default fixed icount shift
        derives from it (an approximation: symmetric RR splits the
        virtual time across the cores; at launch `Machine.spawn` passes
        the machine's effective CPU count, which supersedes this count).
        ``cores`` must be a positive int (bool rejected); no core clock
        gives no total rate and the reference-frequency fallback.  The
        declared peers are the run's participant set: each must attach
        with ``time.lockstep`` and is claimed.  Only before the
        composition freezes (the first admission or `Machine.spawn` with
        ``link=``): `LinkError` after.
        """
        if self._time is None or not self._time.lockstep:
            raise LinkError('declare() needs a clock_synchronized policy')
        self._time.declare(peer_id, cpu_hz, cores)

    def run_until(self, target_ns: int,
                  timeout: Optional[float] = None) -> Dict[str, Any]:
        """
        Grant up to the master virtual time ``target_ns`` (the last
        grant may be shorter than the quantum) and wait for the barrier
        there: every participant WAITING at ``base + target_ns``.
        Returns `time_status`.

        The first call starts the claim gate's deadline (D34): every
        declared peer must be claimed and WAITING within the policy's
        ``claim_timeout_ms`` from then, or the run fails with a claim
        timeout, also for a peer that never attaches.

        :raise LockstepError: the run failed (also before the call).
        :raise TimeoutError: not there within ``timeout`` seconds.
        :raise ValueError: ``target_ns`` is before the master time.
        :raise LinkError: no peer was declared.
        """
        if self._time is None:
            raise LinkError('run_until() needs a clock_synchronized policy')
        return self._time.run_until(target_ns, timeout)

    def time_status(self, history: bool = False) -> Optional[Dict[str, Any]]:
        """
        The time master's report (synchronization-design.md sections 6
        and 9.1), or None without ``sync``: ``mode``,
        ``barrier_active``, ``state`` (idle, claiming, running, held,
        failed, closed), ``failure``, the ``requested`` and applied
        ``quantum_ns``/``quantum_cycles``/``reference_hz`` (with
        ``reference_source``), ``virtual_ns`` (granted master time),
        ``barrier_virtual_ns`` (at the last completed barrier),
        ``rounds``, ``barriers``, ``host_ns`` (first grant to last
        barrier), ``virtual_to_host_ratio``, ``effective_hz`` (reference
        cycles per host second), ``barrier_latency_ns`` (round trip from
        a round's GRANTs to its last WAITING: count, mean, p50, p95,
        max), ``skew_ns`` (``max``: the largest WAITING past its ledger;
        ``peer_spread_max``/``peer_spread_mean``: the spread of the
        peers' elapsed virtual time at a barrier), the CLOCK counters,
        ``rtc`` (mode, start and the spread of the peers' emulated RTC
        seconds at their last WAITING) and per participant in ``peers``
        its claim, grants, ledger, base and last WAITING time, skew,
        host time spent waiting for the others and counters, its
        ``cpu_hz``, ``cores`` and total peer rate ``total_hz`` (D75;
        None without a declared core clock) and ``icount_shift``;
        ``history=True`` adds each participant's ``(grants, vtime)``
        WAITING log.

        In performance mode (U46) the same keys report no barrier:
        ``barrier_active`` False, ``state`` idle, running or closed,
        ``failure`` None, the quantum keys, ``time_limit_ns``,
        ``virtual_ns`` and ``barrier_virtual_ns`` None (there is no
        master timeline), ``rounds``/``barriers`` 0, ``reference_hz``
        the configured one or 1 GHz (``reference_source``), the
        composition ``virtual_to_host_ratio`` and ``effective_hz`` those
        of the slowest observed peer and ``host_ns`` the longest peer
        window; ``skew_ns`` ``max`` is the largest lead of a peer over
        the slowest one and ``peer_spread_max``/``peer_spread_mean`` the
        spread of the estimated peer virtual times at each CLOCK.
        ``peers`` has every admitted peer: ``attached``,
        ``down_reason``, its pacing source (``pacing``: ``host``,
        ``icount`` or ``icount_auto``; ``icount``; ``icount_shift``;
        None unless this session was attached by `Machine.spawn`),
        ``base_vtime_ns`` and ``virtual_ns`` (its first and latest
        CLOCK), ``elapsed_ns``, ``host_ns`` (the receive-time window
        between them), ``virtual_to_host_ratio`` and ``effective_hz``
        over that window (None before two CLOCKs), ``skew_ns`` and
        ``max_skew_ns`` (its lead over the slowest peer), the CLOCK
        counters and ``rtc_s`` (None unless `Machine.spawn` applied the
        policy's RTC).  The composition ratio and ``host_ns`` count the
        attached peers only.  ``history`` has no effect there.  In
        lockstep, ``others`` has the CLOCK counters of the peers that are
        not participants (e.g. a plain port peer's heartbeats).
        """
        if self._time is None:
            return None
        return self._time.status(history)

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
        """Stop listening, BYE to every session and close them (this
        ends a lockstep run without a failure)."""
        with self._lock:
            self._closed = True
            listeners = list(self._listeners)
        if self._time is not None:
            self._time.close()
        for listener in listeners:
            listener.close()    # also aborts handshakes in progress
        with self._lock:
            helpers = list(self._helpers)
        for thread in helpers:
            if thread is not threading.current_thread():
                thread.join(5)
        with self._lock:
            sessions = list(self._sessions)
        with self._lock:
            segments = list(self._segments.values())
        for segment in segments:
            # the CAN segments' SocketCAN bridges stop reading
            segment._close()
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
        """
        Register a peer at PORTS and bind its linked ports; the time
        master's refusal comes before the peer is visible to routing.
        """
        refusal = None if self._time is None else \
            self._time.admit_check(sess)
        notices: List[Tuple[Session, int, str]] = []
        with self._lock:
            if self._closed:
                return 'ERR_CLOSED', 'coordinator closed'
            if sess.peer_id in self._peers:
                return 'ERR_BUSY', f'peer id {sess.peer_id} in use'
            if refusal is None:
                self._bind(sess)
                notices = self._partner_notices(
                    sess, 'reconnect', f'new session {sess.session_id}')
        if refusal is not None:
            if refusal[2] is not None and self._time is not None:
                self._time.fail(refusal[2])
            return refusal[0], refusal[1]
        # before sess's WELCOME: each notice is queued ahead of anything
        # the partner can get from the new session
        self._send_notices(notices)
        return None

    def _bind(self, sess: Session) -> None:
        """Bind ``sess``'s linked ports and publish it (_lock held)."""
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
                # a segment port: any direction of a port of the
                # segment's kind (eth or can; an input-only port
                # receives floods, an output-only one only sends)
                found = self._segment_ports.get((sess.peer_id, decl.name))
                if found is None or decl.kind != found[0].port_kind:
                    continue
            elif other[0] in self._peers:
                peer = self._peers[other[0]]
                them = peer.decls.get(other[1])
                if them is None or not them.id or \
                   not _compatible(decl, them):
                    continue
            decl.id = next_id
            sess.by_id[next_id] = decl
            next_id += 1
        if self._time is not None:
            self._time.attach(sess)
        self._peers[sess.peer_id] = sess
        self._segment_event(sess, 'up')

    def _partner_notices(self, sess: Session, event: str,
                         detail: str) -> List[Tuple[Session, int, str]]:
        """
        The RESET lifecycle notices (D57, U334) for the point-to-point
        link partners of ``sess``'s bound ports, after ``event``
        (``reconnect``: a new session bound them; ``down``; ``reset``:
        its RESET notice): ``(partner session, its bound port id,
        reason)`` for each partner that is admitted, WELCOMEd, not DOWN
        and has its linked port bound.  ``reconnect`` is sent only for a
        port that an earlier session of the peer bound: a port no
        earlier session of the peer bound has no state at its partner
        (the first attach sends none).  Segment ports are left to
        `_segment_event`.  _lock held; the caller sends with
        `_send_notices` after releasing it.  A closing coordinator
        (`close`) sends none: its sessions are ending with a BYE.
        """
        notices: List[Tuple[Session, int, str]] = []
        if self._closed:
            return notices
        for decl in sess.by_id.values():
            ref = (sess.peer_id, decl.name)
            other = self._links.get(ref)
            if other is None:
                continue
            if event == 'reconnect':
                if ref not in self._was_bound:
                    self._was_bound.add(ref)
                    continue
            dst = self._peers.get(other[0])
            if dst is None or dst is sess or not dst.up.is_set() or \
               dst.is_down:
                continue
            them = dst.decls.get(other[1])
            if them is None or not them.id:
                continue
            reason = f'partner {sess.peer_id}/{decl.name} {event}'
            if detail:
                reason = f'{reason}: {detail}'
            notices.append((dst, them.id, wire.detail(reason)))
        return notices

    def _send_notices(self, notices: List[Tuple[Session, int, str]]) -> None:
        """
        Send each RESET notice of `_partner_notices` (no lock held).
        A notice is an event: a partner over ``max_queue_bytes`` gets
        none (its ``stats['backpressure']``), and a failed send is the
        partner's, never the affected session's; either is counted in
        ``stats['reset_dropped']``, a sent one in ``stats['reset_sent']``.
        """
        for dst, port_id, reason in notices:
            if dst.backlog >= self.max_queue_bytes:
                dst.stats['backpressure'] += 1
                self._bump('reset_dropped')
                continue
            env = wire.make(self.pb, 'MSG_RESET', port=port_id,
                            vtime_ns=self.clock())
            env.reset.reason = reason
            try:
                dst.send(env)
            except (LinkDown, OversizeFrame):
                self._bump('reset_dropped')
            else:
                self._bump('reset_sent')

    def _detach(self, sess: Session, reason: str) -> None:
        admitted = False
        notices: List[Tuple[Session, int, str]] = []
        with self._lock:
            if sess.peer_id and self._peers.get(sess.peer_id) is sess:
                del self._peers[sess.peer_id]
                admitted = True
                self._segment_event(sess, 'down')
                notices = self._partner_notices(sess, 'down', reason)
            if sess in self._sessions:
                self._sessions.remove(sess)
            orphans = list(sess.relay.values())
            sess.relay.clear()
        for entry in orphans:
            env = self.pb.Envelope(corr_id=entry.corr, port=entry.port)
            entry.origin.send_error(env, 'ERR_CLOSED',
                                    f'peer {sess.peer_id} went down')
        self._send_notices(notices)
        if admitted and self.on_down is not None:
            try:
                self.on_down(sess.peer_id, reason)
            except Exception:  # pylint: disable=broad-except
                LOG.exception('on_down failed')
        if self._time is not None:
            if admitted:
                self._time.down(sess, reason)
            elif sess.peer_id:
                self._time.down_unadmitted(sess, reason)

    def _on_reset(self, sess: Session, reason: str) -> None:
        notices: List[Tuple[Session, int, str]] = []
        with self._lock:
            if self._peers.get(sess.peer_id) is sess:
                self._segment_event(sess, 'reset')
                notices = self._partner_notices(sess, 'reset', reason)
        # on sess's reader thread, before it reads its next frame: the
        # notice is queued ahead of anything sess sends after its RESET
        self._send_notices(notices)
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
        with self._lock:
            found = self._segment_ports.get((src.peer_id, decl.name))
        if found is not None:
            # an eth or can port of a segment: STREAM_DATA only
            # (wire.KIND)
            found[0]._ingress(src, found[1], env, payload)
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


DEFAULT_SEGMENT_BUFFER_FRAMES = 65536
DEFAULT_SEGMENT_BUFFER_BYTES = 16 * 1024 * 1024


class _Buffered(NamedTuple):
    """A frame a D-strict segment holds until the next barrier."""
    stamp: int              # master-timeline ns (_TimeMaster.stamp)
    index: int              # ingress segment port
    seq: int                # arrival order in the segment
    src: Optional['Session']    # None: the uplink
    env: Any                # the source's envelope, None for the uplink
    payload: bytes


class EthSegment:
    """
    An Ethernet segment: a learning switch medium in the coordinator
    (U326, D47 stage 1, P2 over the P3 core of switch.py; the module
    docstring has the forwarding, ordering and backpressure rules).
    Made by `Coordinator.add_segment`; public API (D50), exported from
    `pyqemu.link`.

    :param max_entries: MACs the table holds at most.
    :param aging_ns: MAC aging time: virtual ns of the master timeline
        with a ``clock_synchronized`` policy, host ns otherwise.
    :param max_frame: the longest frame forwarded, bytes.
    :param rate_frames: frames a port accepts per ``rate_window_ns`` (on
        the same clock as aging); None: no rate bound.
    :param rate_window_ns: the rate window.
    :param max_buffer_frames: D-strict: frames held between two barriers
        at most (more are dropped and counted).  Each port holds at most
        its fair share, ``max_buffer_frames`` divided by the number of
        segment ports (at least 1), so a flooding port cannot starve
        the others.
    :param max_buffer_bytes: D-strict: payload bytes held at most; a
        port's share is the same fraction, but never less than one
        ``max_frame``.
    :param host_clock: the host clock in ns of performance mode (and of
        a coordinator without a policy); defaults to
        `time.monotonic_ns` (a test injects its own).

    A segment may also have one host-network uplink
    (`attach_uplink`, U328), a port whose far side is a QEMU host
    backend (`pyqemu.link.uplink`).
    """

    # pylint: disable=too-many-instance-attributes

    port_kind = 'PORT_ETH'      # the kind of port the segment carries

    def __init__(self, coord: 'Coordinator', name: str, *,
                 max_entries: int = switch.DEFAULT_MAX_ENTRIES,
                 aging_ns: int = switch.DEFAULT_AGING_NS,
                 max_frame: int = switch.DEFAULT_MAX_FRAME,
                 rate_frames: Optional[int] = switch.DEFAULT_RATE_FRAMES,
                 rate_window_ns: int = switch.DEFAULT_RATE_WINDOW_NS,
                 max_buffer_frames: int = DEFAULT_SEGMENT_BUFFER_FRAMES,
                 max_buffer_bytes: int = DEFAULT_SEGMENT_BUFFER_BYTES,
                 host_clock: Optional[Callable[[], int]] = None):
        # pylint: disable=too-many-arguments
        for key, value in (('max_buffer_frames', max_buffer_frames),
                           ('max_buffer_bytes', max_buffer_bytes)):
            if isinstance(value, bool) or not isinstance(value, int) or \
               value < 1:
                raise ValueError(f'{key} {value!r}')
        if host_clock is not None and not callable(host_clock):
            raise TypeError('host_clock must be callable')
        self.coord = coord
        self.name = name
        self.max_buffer_frames = max_buffer_frames
        self.max_buffer_bytes = max_buffer_bytes
        self._host_clock = host_clock or time.monotonic_ns
        self._core = switch.ForwardingCore(
            max_entries=max_entries, aging_ns=aging_ns, max_frame=max_frame,
            rate_frames=rate_frames, rate_window_ns=rate_window_ns)
        # _lock guards the core, the ports and the buffer; it nests
        # inside coord._lock and is never held across a send.
        # _flush_lock keeps two barriers' deliveries apart.
        self._lock = threading.Lock()
        self._flush_lock = threading.Lock()
        # per index: (peer id, port name), or None for an uplink
        self._refs: List[Optional[PortRef]] = []
        # the active uplink by port index (at most one, D47)
        self._uplinks: Dict[int, uplinkmod.EthUplink] = {}
        self._uplink_starting = False
        # the uplink's port index: made by the first attach, then reused
        self._uplink_index: Optional[int] = None
        # an uplink was attached: the run is not repeatable (D47)
        self._uplinked = False
        self._closed = False
        self._buffer: List[_Buffered] = []
        self._buffer_bytes = 0
        # what each port holds in the buffer: [frames, bytes]
        self._held: List[List[int]] = []
        # the lockstep run failed or closed (_discard): nothing is held
        # any more, a later frame is dropped at ingress
        self._over = False
        self._seq = 0
        self.counters: Dict[str, int] = {
            'flushes': 0, 'buffered_max': 0, 'dropped_buffer': 0,
            'discarded': 0}

    def __repr__(self) -> str:
        return f'<EthSegment {self.name} {len(self._refs)} ports>'

    @property
    def strict(self) -> bool:
        """D-strict: frames wait for the lockstep barrier."""
        master = self.coord._time
        return master is not None and master.lockstep

    # -- composition ------------------------------------------------------

    def attach(self, peer_id: str, port: str) -> int:
        """
        Attach the ``eth`` port ``port`` of ``peer_id``, before the peer
        attaches (as `Coordinator.connect`); return its segment port
        index, the tie-break of the D-strict order.  A port joins one
        link or one segment.
        """
        if not isinstance(peer_id, str) or not peer_id or \
           not isinstance(port, str) or not port:
            raise ValueError(f'port ({peer_id!r}, {port!r})')
        return self.coord._attach_segment(self, (peer_id, port))

    def _new_index(self, ref: Optional[PortRef]) -> int:
        """_lock held."""
        index = len(self._refs)
        self._refs.append(ref)
        self._held.append([0, 0])
        self._core.add_port(index)
        return index

    def _add_port(self, ref: PortRef) -> int:
        """coord._lock held."""
        with self._lock:
            return self._new_index(ref)

    def attach_uplink(self, netdev: str,
                      **options: Any) -> uplinkmod.EthUplink:
        """
        Attach a host-network uplink (U328, D47; `pyqemu.link.uplink`
        has the semantics): start a guest-less QEMU child whose
        ``netdev`` backend (``tap``/``bridge`` on Linux, ``vmnet-*`` on
        macOS, ``user`` only with ``slirp=True``) is joined to a new
        port of this segment; return the `EthUplink` once the child is
        initialised.  ``options`` are those of `EthUplink` (``binary``
        is required).  Off by default; at most one active uplink per
        segment (there is no STP; a second raises `ValueError`).  The
        segment has one uplink port index, made by the first successful
        attach: an uplink that went away (child exit, `close`) leaves it
        down with its counters, and the next uplink reuses it.  The
        child's failure to start, or its exit before it is attached,
        raises `OSError` and attaches nothing.  Frames from the host are
        stamped on arrival (under lockstep: the master time of the last
        barrier), so a run with an uplink is not repeatable (`status`
        ``repeatable``).  Public API (U328, D93).
        """
        for key in ('deliver', 'on_closed'):
            if key in options:
                raise TypeError(f'{key} is set by the segment')
        options.setdefault('name', f'{self.name}/uplink')
        holder: Dict[str, int] = {}
        uplink: uplinkmod.EthUplink
        uplink = uplinkmod.EthUplink(
            netdev, deliver=lambda frame: self._uplink_ingress(
                holder['index'], frame) if 'index' in holder else None,
            on_closed=lambda: self._uplink_gone(uplink), **options)
        with self._lock:
            if self._closed:
                raise ValueError(f'segment {self.name} is closed')
            if self._uplinks or self._uplink_starting:
                raise ValueError(f'segment {self.name} already has an '
                                 'uplink (one per segment: no STP)')
            self._uplink_starting = True
        try:
            with self.coord._lock:
                others = [s.name for s in self.coord._segments.values()
                          if s is not self and isinstance(s, EthSegment)
                          and s._uplinks]
            if others:
                LOG.warning('%s: segment(s) %s also have an uplink: with '
                            'no STP, a host path between them plus any '
                            'other link between the segments is a loop',
                            self.name, ', '.join(others))
            if self.strict:
                LOG.warning('%s: an uplink injects host-time traffic: '
                            'this lockstep run is not repeatable',
                            self.name)
            uplink.start()
            with self._lock:
                if self._closed:
                    raise ValueError(f'segment {self.name} closed while '
                                     'the uplink started')
                # _lost sets the state before on_closed, which takes
                # _lock: either the child's exit is seen here, or
                # _uplink_gone finds the uplink registered
                if uplink.state != 'up':
                    raise OSError(f'{uplink.name}: went away while '
                                  f'attaching: {uplink.reason}')
                index = self._uplink_index
                if index is None:
                    index = self._uplink_index = self._new_index(None)
                self._core.set_port(index, True, True)
                self._uplinks[index] = uplink
                self._uplinked = True
                holder['index'] = index
        except BaseException:
            uplink.close()
            raise
        finally:
            with self._lock:
                self._uplink_starting = False
        return uplink

    def _uplink_gone(self, uplink: uplinkmod.EthUplink) -> None:
        """``uplink``'s child or stream went away, or it was closed (no
        lock held): if it is attached, its port goes down (entries
        flushed) and a new uplink may be attached."""
        with self._lock:
            for index, attached in list(self._uplinks.items()):
                if attached is uplink:
                    del self._uplinks[index]
                    self._core.set_port(index, False, False)

    def _close(self) -> None:
        """Coordinator.close: stop the uplink and take its port down
        (no lock held)."""
        with self._lock:
            self._closed = True
            uplinks = list(self._uplinks.values())
        for uplink in uplinks:
            uplink.close()
            self._uplink_gone(uplink)

    def _port_event(self, index: int, event: str, sink: bool) -> None:
        """coord._lock held (Coordinator._segment_event)."""
        with self._lock:
            if event == 'reset':
                self._core.flush_port(index)
            else:
                self._core.set_port(index, event == 'up', sink)

    # -- traffic ----------------------------------------------------------

    def _ingress(self, src: 'Session', index: int, env: Any,
                 payload: bytes) -> None:
        """A STREAM_DATA of ``src`` on segment port ``index`` (its
        reader thread, no lock held)."""
        master = self.coord._time
        if master is not None and master.lockstep:
            if not self._hold(master.stamp(src, env.vtime_ns), index, src,
                              env, payload):
                src.stats['dropped'] += 1
            return
        now = self._host_clock()
        with self._lock:
            verdict = self._core.process(index, payload, now)
        self._deliver(src, env, payload, verdict, None)

    def _uplink_ingress(self, index: int, payload: bytes) -> None:
        """A frame the uplink read from the host (its reader thread, no
        lock held), stamped on arrival: under lockstep the master time
        of the last barrier (as a peer that is not a participant), else
        forwarded at once on the host clock."""
        master = self.coord._time
        if master is not None and master.lockstep:
            self._hold(master.stamp_host(), index, None, None, payload)
            return
        now = self._host_clock()
        with self._lock:
            verdict = self._core.process(index, payload, now)
        self._deliver(None, None, payload, verdict, None)

    def _hold(self, stamp: int, index: int, src: Optional['Session'],
              env: Any, payload: bytes) -> bool:
        """D-strict: buffer a frame for the next barrier; False if it
        was dropped (and counted)."""
        # pylint: disable=too-many-arguments
        size = len(payload)
        with self._lock:
            ports = len(self._refs)
            share = max(1, self.max_buffer_frames // ports)
            share_bytes = max(self.max_buffer_bytes // ports,
                              self._core.max_frame)
            held = self._held[index]
            full = len(self._buffer) >= self.max_buffer_frames or \
                self._buffer_bytes + size > self.max_buffer_bytes or \
                held[0] >= share or held[1] + size > share_bytes
            if self._over:
                # the run failed or closed: never held again
                self.counters['discarded'] += 1
                return False
            if full:
                self.counters['dropped_buffer'] += 1
                self._core.count(index, 'dropped_buffer')
                return False
            self._seq += 1
            self._buffer.append(_Buffered(stamp, index, self._seq, src, env,
                                          payload))
            self._buffer_bytes += size
            held[0] += 1
            held[1] += size
            self.counters['buffered_max'] = max(
                self.counters['buffered_max'], len(self._buffer))
            return True

    def _take(self) -> List[_Buffered]:
        """Empty the buffer (_lock held); return what it held."""
        batch, self._buffer = self._buffer, []
        self._buffer_bytes = 0
        for held in self._held:
            held[0] = held[1] = 0
        return batch

    def _discard(self) -> None:
        """The run failed or closed: drop and count the held frames
        (and release their sessions); from now on a frame is dropped at
        ingress and counted the same way."""
        with self._lock:
            self._over = True
            self.counters['discarded'] += len(self._take())

    def _flush(self, barrier_ns: int) -> None:
        """A barrier at master time ``barrier_ns``: process the buffered
        frames in ``(stamp, index, arrival)`` order and forward them
        (Coordinator._barrier, no lock held)."""
        master = self.coord._time
        running = master is not None and master.running()
        with self._flush_lock:
            with self._lock:
                batch = self._take()
                if not running:
                    self._over = True
                    self.counters['discarded'] += len(batch)
                    return
                batch.sort(key=lambda b: (b.stamp, b.index, b.seq))
                decided = [(b, self._core.process(b.index, b.payload,
                                                  b.stamp)) for b in batch]
                self._core.age(barrier_ns)
                if batch:
                    self.counters['flushes'] += 1
            for item, verdict in decided:
                self._deliver(item.src, item.env, item.payload, verdict,
                              item.stamp)

    def _deliver(self, src: Optional['Session'], env: Any, payload: bytes,
                 verdict: switch.Verdict, stamp: Optional[int]) -> None:
        """
        Send one copy per egress port, each checked like a relayed event
        (no lock held).  On receipt (``stamp`` None) a copy keeps the
        originator's ``vtime_ns``.  D-strict (``stamp`` the master-
        timeline stamp; D47 clarification) a copy for a claimed
        participant is rebased onto its timeline (``base + stamp``), so
        its lateness is measured against the same quantum whatever the
        two peers' bases; a copy for a peer that is not a participant
        (no base, no timeline) carries the master-timeline stamp.  A
        frame from the uplink (``src`` and ``env`` None) gets a new
        envelope stamped with the coordinator's clock on receipt; a copy
        for the uplink is queued to the host.
        """
        # pylint: disable=too-many-arguments,too-many-locals,too-many-branches
        if not verdict.egress:
            return
        master = self.coord._time
        coord = self.coord
        drop = 'dropped_flood' if verdict.flood else 'dropped'
        sends = []
        hosts = []
        results: List[Tuple[int, str, int]] = []
        with coord._lock:
            for port in verdict.egress:
                ref = self._refs[port]
                if ref is None:
                    with self._lock:
                        host = self._uplinks.get(port)
                    if host is None:
                        results.append((port, drop, 1))
                    else:
                        hosts.append((port, host))
                    continue
                peer_id, port_name = ref
                dst = coord._peers.get(peer_id)
                them = dst.decls.get(port_name) if dst is not None else None
                if dst is None or not dst.up.is_set() or dst.is_down or \
                   them is None or not them.id or them.dir not in _SINK:
                    results.append((port, drop, 1))
                elif dst.backlog >= coord.max_queue_bytes:
                    dst.stats['backpressure'] += 1
                    results.append((port, drop, 1))
                else:
                    sends.append((port, dst, them.id))
        for port, dst, port_id in sends:
            if env is not None:
                fwd = coord.pb.Envelope()
                fwd.CopyFrom(env)
                fwd.port = port_id
            else:
                fwd = wire.make(coord.pb, 'MSG_STREAM_DATA', port=port_id,
                                vtime_ns=coord.clock())
            if stamp is not None and master is not None:
                base = master.base(dst)
                fwd.vtime_ns = stamp if base is None else base + stamp
            # a failure to send is the target's, never the source's
            try:
                dst.send(fwd, payload)
            except (LinkDown, OversizeFrame):
                results.append((port, drop, 1))
            else:
                results.append((port, 'tx', 1))
                results.append((port, 'tx_bytes', len(payload)))
        for port, host in hosts:
            if host.send(payload):
                results.append((port, 'tx', 1))
                results.append((port, 'tx_bytes', len(payload)))
            else:
                results.append((port, drop, 1))
        if src is not None and not verdict.flood and \
           any(k == drop for _, k, _ in results):
            src.stats['dropped'] += 1
        with self._lock:
            for port, key, n in results:
                self._core.count(port, key, n)

    # -- report -----------------------------------------------------------

    def status(self) -> Dict[str, Any]:
        """
        ``name``, ``mode`` (``strict``: forwarded at the lockstep
        barrier; ``receipt``: on receipt), ``clock`` of aging and rate
        (``virtual`` or ``host``), the table size and bounds, the frames
        ``buffered`` now, the segment ``counters`` (``flushes``:
        barriers that forwarded at least one frame, ``buffered_max``,
        ``dropped_buffer``, ``discarded``: frames held at a failed or
        closed run plus those received after it,
        ``learn_full``), ``repeatable`` (False once an uplink was
        attached: host traffic makes the run non-repeatable, D47) and
        per segment port, by index, ``peer``, ``port`` (both None for an
        uplink port, which has ``uplink``: `EthUplink.status`, while it
        is attached), ``up`` and the counters of
        `switch.PORT_COUNTERS`.
        """
        strict = self.strict
        with self._lock:
            ports = []
            uplinks = dict(self._uplinks)
            for index, ref in enumerate(self._refs):
                peer_id, port = ref if ref is not None else (None, None)
                entry: Dict[str, Any] = {
                    'index': index, 'peer': peer_id, 'port': port,
                    'up': self._core.port_up(index)}
                entry.update(self._core.port_counters(index))
                ports.append(entry)
            counters = dict(self.counters, **self._core.counters)
            out = {
                'name': self.name,
                'mode': 'strict' if strict else 'receipt',
                'clock': 'virtual' if strict else 'host',
                'entries': len(self._core),
                'max_entries': self._core.max_entries,
                'aging_ns': self._core.aging_ns,
                'buffered': len(self._buffer),
                'repeatable': not self._uplinked,
                'counters': counters,
                'ports': ports,
            }
        for entry in ports:
            host = uplinks.get(entry['index'])
            if host is not None:
                entry['uplink'] = host.status()
        return out

    def mac_table(self) -> List[Dict[str, Any]]:
        """The learnt MACs, least recently seen first: ``mac``,
        ``index``, ``peer``, ``port`` (both None for MACs learnt on the
        uplink) and ``last_seen_ns`` (the aging clock)."""
        with self._lock:
            out = []
            for mac, index, seen in self._core.table():
                ref = self._refs[index] or (None, None)
                out.append({'mac': mac, 'index': index, 'peer': ref[0],
                            'port': ref[1], 'last_seen_ns': seen})
            return out


class _CanBuffered(NamedTuple):
    """A frame a D-strict CAN segment holds until the next barrier."""
    stamp: int              # master-timeline ns
    index: int              # ingress segment port
    seq: int                # arrival order in the segment
    src: Optional['Session']    # None: a SocketCAN bridge
    env: Any                # the source's envelope, None for a bridge
    payload: bytes


CAN_PORT_COUNTERS = ('rx', 'tx', 'dropped', 'malformed', 'dropped_buffer')


class CanSegment:
    """
    A CAN segment: a broadcast CAN medium in the coordinator (U426, D77
    O2 stage B, P2; the module docstring has the forwarding, ordering
    and backpressure rules).  Made by `Coordinator.add_can_segment`.

    Its ports are peers' ``can`` ports (`attach`) and SocketCAN bridges
    (`attach_socketcan`), each with an index in attach order, the
    tie-break of the D-strict order.  A frame from one port goes to
    every other port that is up and a sink, and to every bridge; it
    never goes back to its source.

    :param max_buffer_frames: D-strict: frames held between two
        barriers at most; each port holds at most its fair share,
        ``max_buffer_frames`` divided by the number of ports (at least
        1).
    :param max_buffer_bytes: D-strict: payload bytes held at most; a
        port's share is the same fraction, never less than one frame.
    """

    # pylint: disable=too-many-instance-attributes

    port_kind = 'PORT_CAN'      # the kind of port the segment carries

    def __init__(self, coord: 'Coordinator', name: str, *,
                 max_buffer_frames: int = DEFAULT_SEGMENT_BUFFER_FRAMES,
                 max_buffer_bytes: int = DEFAULT_SEGMENT_BUFFER_BYTES):
        for key, value in (('max_buffer_frames', max_buffer_frames),
                           ('max_buffer_bytes', max_buffer_bytes)):
            if isinstance(value, bool) or not isinstance(value, int) or \
               value < 1:
                raise ValueError(f'{key} {value!r}')
        self.coord = coord
        self.name = name
        self.max_buffer_frames = max_buffer_frames
        self.max_buffer_bytes = max_buffer_bytes
        # _lock guards the ports, the bridges and the buffer; it nests
        # inside coord._lock and is never held across a send.
        # _flush_lock keeps two barriers' deliveries apart.
        self._lock = threading.Lock()
        self._flush_lock = threading.Lock()
        # per index: (peer id, port name) or None for a bridge
        self._refs: List[Optional[PortRef]] = []
        self._bridges: Dict[int, canframe.SocketCanBridge] = {}
        self._up: List[bool] = []
        self._sink: List[bool] = []
        self._counters: List[Dict[str, int]] = []
        self._buffer: List[_CanBuffered] = []
        self._buffer_bytes = 0
        self._held: List[List[int]] = []
        self._over = False
        self._closed = False
        self._seq = 0
        self.counters: Dict[str, int] = {
            'flushes': 0, 'buffered_max': 0, 'dropped_buffer': 0,
            'discarded': 0, 'malformed': 0, 'resets': 0}

    def __repr__(self) -> str:
        return f'<CanSegment {self.name} {len(self._refs)} ports>'

    @property
    def strict(self) -> bool:
        """D-strict: frames wait for the lockstep barrier."""
        master = self.coord._time
        return master is not None and master.lockstep

    # -- composition ------------------------------------------------------

    def attach(self, peer_id: str, port: str) -> int:
        """
        Attach the ``can`` port ``port`` of ``peer_id``, before the peer
        attaches (as `Coordinator.connect`); return its segment port
        index.  A port joins one link or one segment.
        """
        if not isinstance(peer_id, str) or not peer_id or \
           not isinstance(port, str) or not port:
            raise ValueError(f'port ({peer_id!r}, {port!r})')
        return self.coord._attach_segment(self, (peer_id, port))

    def _new_index(self, ref: Optional[PortRef]) -> int:
        """_lock held."""
        index = len(self._refs)
        self._refs.append(ref)
        self._up.append(ref is None)
        self._sink.append(ref is None)
        self._counters.append({k: 0 for k in CAN_PORT_COUNTERS})
        self._held.append([0, 0])
        return index

    def _add_port(self, ref: PortRef) -> int:
        """coord._lock held."""
        with self._lock:
            return self._new_index(ref)

    def attach_socketcan(self, ifname: str = canframe.DEFAULT_IFNAME, *,
                         ensure_fd: bool = False, ensure_xl: bool = False,
                         error_frames: bool = False,
                         retry_s: float = canframe.DEFAULT_RETRY_S,
                         socket_factory: Optional[Callable[..., Any]] = None,
                         mtu_probe: Optional[Callable[..., Any]] = None,
                         link_probe: Optional[Callable[..., Any]] = None,
                         start: bool = True) -> canframe.SocketCanBridge:
        """
        Bridge the Linux SocketCAN interface ``ifname`` (default
        ``vcan0``) to this segment (`pyqemu.link.can.SocketCanBridge`
        has the semantics).  One bridge per interface name per segment
        (a second raises `ValueError`); another segment of the
        coordinator bridging the same interface is a frame loop through
        the host and is logged as a warning.  The socket is opened here:
        a host without SocketCAN, an unknown interface (``ENODEV``) or an
        unmet ``ensure_fd`` raises `OSError`, ``ensure_xl=True`` raises
        `ValueError`; an interface that is down gives a bridge in state
        ``down`` that comes up with it.  A bridge whose interface goes
        away (state ``closed``) is dropped from the segment, so the name
        can be attached again (a new port index).  ``start=False`` leaves
        the reader stopped (tests drive `SocketCanBridge.pump`).
        """
        # pylint: disable=too-many-arguments
        bridge = canframe.SocketCanBridge(
            ifname, deliver=lambda payload: None, ensure_fd=ensure_fd,
            ensure_xl=ensure_xl, error_frames=error_frames,
            socket_factory=socket_factory, mtu_probe=mtu_probe,
            link_probe=link_probe, retry_s=retry_s,
            name=f'{self.name}/socketcan:{ifname}')
        with self._lock:
            if self._closed:
                raise ValueError(f'segment {self.name} is closed')
            if any(b.ifname == ifname for b in self._bridges.values()):
                raise ValueError(f'segment {self.name} already bridges '
                                 f'{ifname}')
        with self.coord._lock:
            segments = [s for s in self.coord._segments.values()
                        if s is not self and isinstance(s, CanSegment)]
        # each segment's bridges under its own lock, one lock at a time
        others = [s.name for s in segments if ifname in s._ifnames()]
        if others:
            LOG.warning('%s: %s is also bridged by segment(s) %s: frames '
                        'loop through the host', self.name, ifname,
                        ', '.join(others))
        bridge.open()
        with self._lock:
            if self._closed or any(b.ifname == ifname
                                   for b in self._bridges.values()):
                bridge.close()
                raise ValueError(f'segment {self.name}: {ifname} attached '
                                 f'concurrently or segment closed')
            index = self._new_index(None)
            self._bridges[index] = bridge
        bridge.set_deliver(
            lambda payload, index=index: self._bridge_ingress(index,
                                                              payload))
        bridge.set_on_closed(
            lambda index=index, bridge=bridge: self._bridge_gone(index,
                                                                 bridge))
        if start:
            bridge.start_reader()
        return bridge

    def _ifnames(self) -> List[str]:
        """The interface names bridged now."""
        with self._lock:
            return [b.ifname for b in self._bridges.values()]

    def _bridge_gone(self, index: int,
                     bridge: canframe.SocketCanBridge) -> None:
        """A bridge's interface went away (ENODEV/ENXIO; its thread, no
        lock held): drop it so the name can be attached again; the port
        index stays, down, with its counters."""
        with self._lock:
            if self._bridges.get(index) is bridge:
                del self._bridges[index]
                self._up[index] = False
                self._sink[index] = False
        bridge.close()

    def bridges(self) -> List[canframe.SocketCanBridge]:
        """The SocketCAN bridges, in attach order."""
        with self._lock:
            return [self._bridges[i] for i in sorted(self._bridges)]

    def _close(self) -> None:
        """Coordinator.close: stop every bridge (no lock held)."""
        with self._lock:
            self._closed = True
            bridges = list(self._bridges.values())
        for bridge in bridges:
            bridge.close()

    def _port_event(self, index: int, event: str, sink: bool) -> None:
        """coord._lock held (Coordinator._segment_event): a CAN bus keeps
        no per-port state, so ``reset`` is only counted."""
        with self._lock:
            if event == 'reset':
                self.counters['resets'] += 1
            else:
                self._up[index] = event == 'up'
                self._sink[index] = sink

    # -- traffic ----------------------------------------------------------

    def _count(self, index: int, key: str, n: int = 1) -> None:
        """_lock held."""
        self._counters[index][key] += n

    def _ingress(self, src: 'Session', index: int, env: Any,
                 payload: bytes) -> None:
        """A STREAM_DATA of ``src`` on segment port ``index`` (its reader
        thread, no lock held)."""
        fault = canframe.check(payload)
        if fault is not None:
            with self._lock:
                self.counters['malformed'] += 1
                self._count(index, 'malformed')
            src._fail(env, 'ERR_MALFORMED', fault)
            return
        with self._lock:
            self._count(index, 'rx')
        master = self.coord._time
        if master is not None and master.lockstep:
            if not self._hold(master.stamp(src, env.vtime_ns), index, src,
                              env, payload):
                src.stats['dropped'] += 1
            return
        self._deliver(index, src, env, payload, None, env.vtime_ns)

    def _bridge_ingress(self, index: int, payload: bytes) -> None:
        """An O3 payload a bridge read from the host (its reader thread,
        no lock held); delivered whatever the guests' run state (O9)."""
        with self._lock:
            self._count(index, 'rx')
        master = self.coord._time
        if master is not None and master.lockstep:
            self._hold(master.stamp_host(), index, None, None, payload)
            return
        self._deliver(index, None, None, payload, None, self.coord.clock())

    def _hold(self, stamp: int, index: int, src: Optional['Session'],
              env: Any, payload: bytes) -> bool:
        """Buffer a frame for the next barrier; False if dropped."""
        # pylint: disable=too-many-arguments
        size = len(payload)
        with self._lock:
            ports = max(1, len(self._refs))
            share = max(1, self.max_buffer_frames // ports)
            share_bytes = max(self.max_buffer_bytes // ports,
                              canframe.FRAME_SIZE)
            held = self._held[index]
            if self._over:
                self.counters['discarded'] += 1
                return False
            if len(self._buffer) >= self.max_buffer_frames or \
               self._buffer_bytes + size > self.max_buffer_bytes or \
               held[0] >= share or held[1] + size > share_bytes:
                self.counters['dropped_buffer'] += 1
                self._count(index, 'dropped_buffer')
                return False
            self._seq += 1
            self._buffer.append(_CanBuffered(stamp, index, self._seq, src,
                                             env, payload))
            self._buffer_bytes += size
            held[0] += 1
            held[1] += size
            self.counters['buffered_max'] = max(
                self.counters['buffered_max'], len(self._buffer))
            return True

    def _take(self) -> List[_CanBuffered]:
        """Empty the buffer (_lock held); return what it held."""
        batch, self._buffer = self._buffer, []
        self._buffer_bytes = 0
        for held in self._held:
            held[0] = held[1] = 0
        return batch

    def _discard(self) -> None:
        """The run failed or closed: drop and count the held frames; a
        later frame is dropped at ingress."""
        with self._lock:
            self._over = True
            self.counters['discarded'] += len(self._take())

    def _flush(self, barrier_ns: int) -> None:
        """A barrier at master time ``barrier_ns``: forward the held
        frames in ``(stamp, index, arrival)`` order (no lock held)."""
        master = self.coord._time
        running = master is not None and master.running()
        with self._flush_lock:
            with self._lock:
                batch = self._take()
                if not running:
                    self._over = True
                    self.counters['discarded'] += len(batch)
                    return
                batch.sort(key=lambda b: (b.stamp, b.index, b.seq))
                if batch:
                    self.counters['flushes'] += 1
            for item in batch:
                self._deliver(item.index, item.src, item.env, item.payload,
                              item.stamp, item.stamp)

    def _deliver(self, index: int, src: Optional['Session'], env: Any,
                 payload: bytes, stamp: Optional[int],
                 vtime_ns: int) -> None:
        """
        Send one copy to every other port (no lock held), each checked
        like a relayed event.  On receipt (``stamp`` None) a copy keeps
        the source's ``vtime_ns`` (a bridge's: the coordinator clock at
        its read).  D-strict, a copy for a claimed participant is
        rebased onto its timeline (``base + stamp``), one for another
        peer carries the stamp.  Bridges get the frame as a SocketCAN
        write.
        """
        # pylint: disable=too-many-arguments,too-many-locals
        del src     # the source never gets its own frame back
        master = self.coord._time
        coord = self.coord
        sends = []
        bridges = []
        results: List[Tuple[int, str]] = []
        with coord._lock:
            with self._lock:
                targets = [(i, ref, self._up[i], self._sink[i],
                            self._bridges.get(i))
                           for i, ref in enumerate(self._refs) if i != index]
            for port, ref, up, sink, bridge in targets:
                if ref is None:
                    if bridge is not None:
                        bridges.append((port, bridge))
                    continue
                dst = coord._peers.get(ref[0])
                them = dst.decls.get(ref[1]) if dst is not None else None
                if not up or not sink or dst is None or \
                   not dst.up.is_set() or dst.is_down or them is None or \
                   not them.id or them.dir not in _SINK:
                    results.append((port, 'dropped'))
                elif dst.backlog >= coord.max_queue_bytes:
                    dst.stats['backpressure'] += 1
                    results.append((port, 'dropped'))
                else:
                    sends.append((port, dst, them.id))
        for port, dst, port_id in sends:
            if env is not None:
                fwd = coord.pb.Envelope()
                fwd.CopyFrom(env)
                fwd.port = port_id
            else:
                fwd = wire.make(coord.pb, 'MSG_STREAM_DATA', port=port_id,
                                vtime_ns=vtime_ns)
            if stamp is not None and master is not None:
                base = master.base(dst)
                fwd.vtime_ns = stamp if base is None else base + stamp
            # a failure to send is the target's, never the source's
            try:
                dst.send(fwd, payload)
            except (LinkDown, OversizeFrame):
                results.append((port, 'dropped'))
            else:
                results.append((port, 'tx'))
        for port, bridge in bridges:
            results.append((port, 'tx' if bridge.send(payload)
                            else 'dropped'))
        with self._lock:
            for port, key in results:
                self._count(port, key)

    # -- report -----------------------------------------------------------

    def status(self) -> Dict[str, Any]:
        """
        ``name``, ``mode`` (``strict``: forwarded at the lockstep
        barrier; ``receipt``: on receipt), the frames ``buffered`` now,
        the segment ``counters`` (``flushes``, ``buffered_max``,
        ``dropped_buffer``, ``discarded``, ``malformed``, ``resets``)
        and per port, by index, ``peer`` and ``port`` (a peer port) or
        ``socketcan`` (a bridge's `SocketCanBridge.status`), ``up`` and
        the counters of `CAN_PORT_COUNTERS`.
        """
        strict = self.strict
        with self._lock:
            ports = []
            bridges = dict(self._bridges)
            for index, ref in enumerate(self._refs):
                entry: Dict[str, Any] = {'index': index, 'up': self._up[index]}
                if ref is not None:
                    entry['peer'], entry['port'] = ref
                entry.update(self._counters[index])
                ports.append(entry)
            out = {
                'name': self.name,
                'mode': 'strict' if strict else 'receipt',
                'buffered': len(self._buffer),
                'counters': dict(self.counters),
                'ports': ports,
            }
        for entry in ports:
            bridge = bridges.get(entry['index'])
            if bridge is not None:
                entry['socketcan'] = bridge.status()
                entry['up'] = entry['socketcan']['state'] == 'up'
        return out
