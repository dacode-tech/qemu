# SPDX-License-Identifier: GPL-2.0-or-later
"""
The L2 forwarding core of the pyqemu vSwitch (P3; U326, D47 stage 1).

A pure-Python learning switch with no transport, no clock and no
thread: the caller (the coordinator medium `EthSegment` of
coordinator.py, P2; later a switch peer, P1) owns the ports, the time
and the locking, and passes the time of each call explicitly.  The
rules (.agents/knowledge/patterns/pyqemu-vswitch.md section 2.3):

- **Learning.**  A valid frame received on port p records
  ``source MAC -> p``.  A frame whose source MAC is a multicast (or
  broadcast) address is invalid: it is dropped and counted, never
  learnt.  A source seen on another port moves (``moved``).
- **Forwarding.**  A known unicast destination goes to its port only;
  one learnt on the ingress port itself is filtered (never sent back).
  An unknown unicast, broadcast or multicast destination is flooded to
  every other port that is up and can receive.  There is no IGMP/MLD
  snooping.
- **V0 VLANs** (D47).  802.1Q tags are not parsed: a tagged frame
  passes through byte for byte and every VLAN shares the one learning
  table.  Isolation needs separate segments.
- **Bounds.**  A frame shorter than an Ethernet header (14 bytes) or
  longer than ``max_frame`` is invalid.  The table holds at most
  ``max_entries`` MACs; a new MAC past it is not learnt (``learn_full``)
  and its traffic floods, existing entries stay.  Each port accepts at
  most ``rate_frames`` frames per ``rate_window_ns`` window of the
  caller's clock (``dropped_rate`` past it; None: no limit).
- **Aging.**  An entry not refreshed for ``aging_ns`` is removed
  (``aged``) by the first `process` or `age` call at or past that time
  (any frame, valid or not, sweeps the table first).  The clock is
  the caller's: virtual (ns of the lockstep master timeline) in
  clock-synchronized mode, host monotonic ns in performance mode (D47).
  A time earlier than one already seen is taken as the latest one (the
  core's time never goes back), so the owner must bound the times it
  passes: one far-future time would stop aging and pin every rate
  window (the coordinator segment clamps lockstep stamps to the
  granted quantum).
- **Ports.**  `flush_port` removes the entries learnt on a port (port
  DOWN, a new session, a RESET notice); `set_port` brings a port up or
  down.  A port that is down is never an egress, and a frame it sent
  before it went down (still held by the owner) is dropped and counted
  ``dropped_down``.

Nothing a frame carries reaches a host resource: the core only reads
the two MAC addresses at fixed offsets and the frame length.

The core is not thread safe; one owner serialises its calls.  Its
state is per instance (no module-level mutable state), so any number of
segments coexist in one process.

`ForwardingCore`, `Verdict` and `PORT_COUNTERS` are the public API of
this module (D50, U330); they are reached as `pyqemu.link.switch`, not
re-exported from `pyqemu.link`.  The coordinator medium `EthSegment`
is exported from `pyqemu.link`.

`SwitchPeer` (P1, U327) wraps the core as an ordinary link peer: a
`PeerLink` with N ``eth`` ports, each linked point-to-point by
`Coordinator.connect`.  It adds no wire semantics; the coordinator and
the other peers see plain ``eth`` ports and STREAM_DATA, and a port is
flushed on the coordinator's per-port RESET notice of its partner's
DOWN, reconnect or RESET (D57, U334).  `SwitchPeer` is public API
exported from `pyqemu.link` (D58, U333; D50's export list is extended
by D58) and remains available as `pyqemu.link.switch.SwitchPeer`.
"""

import collections
import functools
import logging
import threading
import time
from typing import (Any, Callable, Dict, Iterable, List, NamedTuple,
                    Optional, Tuple, Union)

from .errors import LinkDown, LinkError
from .peer import PeerLink, Port
from .transport import Transport

LOG = logging.getLogger(__name__)

ETH_HEADER = 14         # destination, source, EtherType/TPID
DEFAULT_MAX_ENTRIES = 4096
DEFAULT_AGING_NS = 300 * 1_000_000_000      # IEEE 802.1D default, 300 s
# QEMU's NET_BUFSIZE (include/net/net.h): 4096 + 65536
DEFAULT_MAX_FRAME = 4096 + 65536
DEFAULT_RATE_FRAMES = 100_000
DEFAULT_RATE_WINDOW_NS = 1_000_000_000

BROADCAST = b'\xff' * 6

# Per-port counters, all starting at 0.
PORT_COUNTERS = (
    'rx',               # frames received on the port
    'rx_bytes',
    'tx',               # frame copies sent out of the port
    'tx_bytes',
    'unicast',          # received frames sent to one known port
    'flooded',          # received frames flooded (unknown/bcast/mcast)
    'filtered',         # received frames whose destination is this port
    'dropped_invalid',  # received: runt, over max_frame, multicast
                        # source
    'dropped_down',     # received on a port that is down by now
    'dropped_rate',     # received over the rate bound
    'dropped_buffer',   # received, not held by the owner (D-strict
                        # buffer full); never reached the core
    'dropped',          # unicast copies to this port not delivered
    'dropped_flood',    # flood copies to this port not delivered
    'learnt',           # MACs learnt on this port
    'moved',            # MACs moved to this port from another one
    'aged',             # MACs of this port removed by aging
    'flushed',          # MACs of this port removed by flush_port
)


def mac_str(mac: bytes) -> str:
    """``aa:bb:cc:dd:ee:ff``."""
    return ':'.join(f'{b:02x}' for b in mac)


class Verdict(NamedTuple):
    """What `ForwardingCore.process` decided for one frame."""
    kind: str               # unicast, flood, filtered, invalid, down,
                            # rate
    egress: Tuple[int, ...]  # ports to send a copy to, ascending

    @property
    def flood(self) -> bool:
        """The copies are flood copies."""
        return self.kind == 'flood'


class _Port:  # pylint: disable=too-few-public-methods
    __slots__ = ('up', 'sink', 'counters', 'window', 'in_window')

    def __init__(self) -> None:
        self.up = False
        self.sink = True
        self.counters: Dict[str, int] = dict.fromkeys(PORT_COUNTERS, 0)
        self.window = 0         # start of the rate window
        self.in_window = 0      # frames accepted in it


class ForwardingCore:
    """
    One learning table and its ports (module docstring).

    :param max_entries: MACs the table holds at most.
    :param aging_ns: an entry is removed once not refreshed for this
        long on the caller's clock.
    :param max_frame: the longest valid frame, bytes.
    :param rate_frames: frames a port accepts per ``rate_window_ns``;
        None: no rate bound.
    :param rate_window_ns: the rate window on the caller's clock.
    """

    # pylint: disable=too-many-instance-attributes

    def __init__(self, *, max_entries: int = DEFAULT_MAX_ENTRIES,
                 aging_ns: int = DEFAULT_AGING_NS,
                 max_frame: int = DEFAULT_MAX_FRAME,
                 rate_frames: Optional[int] = DEFAULT_RATE_FRAMES,
                 rate_window_ns: int = DEFAULT_RATE_WINDOW_NS):
        for key, value, low in (('max_entries', max_entries, 1),
                                ('aging_ns', aging_ns, 1),
                                ('max_frame', max_frame, ETH_HEADER),
                                ('rate_window_ns', rate_window_ns, 1)):
            if isinstance(value, bool) or not isinstance(value, int) or \
               value < low:
                raise ValueError(f'{key} {value!r}')
        if rate_frames is not None and (
                isinstance(rate_frames, bool) or
                not isinstance(rate_frames, int) or rate_frames < 1):
            raise ValueError(f'rate_frames {rate_frames!r}')
        self.max_entries = max_entries
        self.aging_ns = aging_ns
        self.max_frame = max_frame
        self.rate_frames = rate_frames
        self.rate_window_ns = rate_window_ns
        self._ports: Dict[int, _Port] = {}
        # MAC -> [port, last seen]; ordered by last seen (refreshed
        # entries move to the end), so aging sweeps from the front
        self._table: 'collections.OrderedDict[bytes, List[int]]' = \
            collections.OrderedDict()
        self._now = 0
        self.counters: Dict[str, int] = {'learn_full': 0}

    # -- ports ------------------------------------------------------------

    def add_port(self, port: int) -> None:
        """Register ``port`` (an int id, down until `set_port`)."""
        if isinstance(port, bool) or not isinstance(port, int) or \
           port in self._ports:
            raise ValueError(f'port {port!r}')
        self._ports[port] = _Port()

    def set_port(self, port: int, up: bool, sink: bool = True) -> None:
        """Bring ``port`` up (an egress if ``sink``) or down; either
        flushes its entries (a new session or a lost one)."""
        entry = self._ports[port]
        self.flush_port(port)
        entry.up = bool(up)
        entry.sink = bool(sink)

    def port_up(self, port: int) -> bool:
        """Whether ``port`` is up."""
        return self._ports[port].up

    def ports(self) -> List[int]:
        """The registered ports, ascending."""
        return sorted(self._ports)

    def count(self, port: int, key: str, n: int = 1) -> None:
        """Add ``n`` to the counter ``key`` of ``port`` (the owner's
        delivery results: tx, tx_bytes, dropped, dropped_flood)."""
        self._ports[port].counters[key] += n

    def port_counters(self, port: int) -> Dict[str, int]:
        """A copy of the counters of ``port``."""
        return dict(self._ports[port].counters)

    # -- table ------------------------------------------------------------

    def _advance(self, now: int) -> int:
        self._now = max(self._now, int(now))
        return self._now

    def age(self, now: int) -> int:
        """Remove the entries not refreshed for ``aging_ns`` at
        ``now``; return how many."""
        now = self._advance(now)
        removed = 0
        while self._table:
            mac, (port, seen) = next(iter(self._table.items()))
            if now - seen < self.aging_ns:
                break
            del self._table[mac]
            self._ports[port].counters['aged'] += 1
            removed += 1
        return removed

    def flush_port(self, port: int) -> int:
        """Remove the entries learnt on ``port``; return how many."""
        macs = [m for m, (p, _) in self._table.items() if p == port]
        for mac in macs:
            del self._table[mac]
        self._ports[port].counters['flushed'] += len(macs)
        return len(macs)

    def lookup(self, mac: bytes) -> Optional[int]:
        """The port ``mac`` was learnt on, or None."""
        entry = self._table.get(bytes(mac))
        return None if entry is None else entry[0]

    def table(self) -> List[Tuple[str, int, int]]:
        """``(mac, port, last seen)`` of every entry, oldest first."""
        return [(mac_str(m), p, s) for m, (p, s) in self._table.items()]

    def __len__(self) -> int:
        return len(self._table)

    def _learn(self, mac: bytes, port: int, now: int) -> None:
        entry = self._table.get(mac)
        if entry is not None:
            if entry[0] != port:
                self._ports[port].counters['moved'] += 1
                entry[0] = port
            entry[1] = now
            self._table.move_to_end(mac)
            return
        if len(self._table) >= self.max_entries:
            self.counters['learn_full'] += 1
            return
        self._table[mac] = [port, now]
        self._ports[port].counters['learnt'] += 1

    # -- forwarding -------------------------------------------------------

    def _rate_ok(self, entry: _Port, now: int) -> bool:
        if self.rate_frames is None:
            return True
        if now - entry.window >= self.rate_window_ns:
            # a fixed window from the first frame after the last one
            entry.window = now
            entry.in_window = 0
        if entry.in_window >= self.rate_frames:
            return False
        entry.in_window += 1
        return True

    def process(self, port: int, frame: bytes, now: int) -> Verdict:
        """
        Learn from and decide the egress of ``frame`` received on
        ``port`` at ``now``; counts the ingress side.  The caller sends
        the copies and reports each result with `count`.
        """
        entry = self._ports[port]
        counters = entry.counters
        now = self._advance(now)
        self.age(now)
        counters['rx'] += 1
        counters['rx_bytes'] += len(frame)
        if not entry.up:
            counters['dropped_down'] += 1
            return Verdict('down', ())
        if not ETH_HEADER <= len(frame) <= self.max_frame or frame[6] & 1:
            counters['dropped_invalid'] += 1
            return Verdict('invalid', ())
        if not self._rate_ok(entry, now):
            counters['dropped_rate'] += 1
            return Verdict('rate', ())
        dst, src = bytes(frame[0:6]), bytes(frame[6:12])
        self._learn(src, port, now)
        if not dst[0] & 1:
            known = self._table.get(dst)
            if known is not None:
                if known[0] == port:
                    counters['filtered'] += 1
                    return Verdict('filtered', ())
                counters['unicast'] += 1
                return Verdict('unicast', (known[0],))
        counters['flooded'] += 1
        return Verdict('flood', tuple(
            p for p in sorted(self._ports)
            if p != port and self._ports[p].up and self._ports[p].sink))


# --- P1: the switch as a link peer -------------------------------------------

_DIRECTIONS = ('in', 'out', 'inout')


class SwitchPeer:
    """
    A learning switch that is an ordinary link peer (P1; D47, U327): a
    `PeerLink` whose ``eth`` ports are the switch ports, over one
    `ForwardingCore` (the rules of the module docstring, the same as the
    coordinator medium's, P2).  Each switch port is linked to one other
    peer's ``eth`` port with `Coordinator.connect`, like any port.

    Forwarding: a frame received on a port is learnt from and forwarded
    on receipt, on the link's reader thread, by `PeerLink.stream_send`
    with the frame's own ``vtime_ns`` (D48): a copy carries the
    originator's stamp, not this switch's clock.  The bytes go out
    unchanged (V0: an 802.1Q tag passes through).  A copy that cannot be
    sent (the session is DOWN) is dropped and counted (``dropped`` or
    ``dropped_flood`` of its port); so is, silently, a known unicast to
    a MAC learnt on an ``in`` port (no copy can leave there; the
    coordinator medium counts a target that is no sink the same way).
    No exception leaves the handler: an unexpected one is logged and
    counted in ``counters['errors']``, and the copies already decided
    for that frame stay counted.

    **Advisory only.**  The switch has no virtual-clock hook, never
    offers ``time.lockstep`` and is no lockstep participant.  It sits
    outside the barrier: each frame takes a second relay leg
    (A -> coordinator -> switch -> coordinator -> B) that the barrier
    does not wait for, so in a clock-synchronized run a copy can arrive
    after the receiver's next GRANT and count late by more than a quantum
    (pyqemu-vswitch.md section 2.5).  Lockstep ordering is not claimed;
    how P1 behaves in lockstep is D47 open item 2 (open).  Use the
    coordinator medium (`Coordinator.add_segment`, P2) for
    clock-synchronized runs.

    Clock: MAC aging and the rate bound run on host time
    (``host_clock``, default `time.monotonic_ns`), as D47 asks for
    performance mode and as the coordinator medium without a policy
    does.  The frames' ``vtime_ns`` is never used as the aging clock:
    stamps of peers with different bases are not comparable, and one
    far-future stamp would stop aging (the core's time is monotone).

    Ports are up once the session is WELCOMEd and bound by the
    coordinator (a port the composition does not link stays down).  The
    switch learns that the link partner of a port went DOWN, reconnected
    (a new session bound the port again; a first attach sends nothing)
    or sent a RESET notice from the coordinator's per-port RESET notice
    (D57, U334; `Port.reset`): the entries learnt on that port only are
    flushed, the port stays up and the other ports keep theirs
    (``resets`` and ``reset_reason`` of `status`).  A partner reconnect
    gives two notices (DOWN, then the new session's bind).  The
    coordinator sends a DOWN notice after releasing its lock, so it may
    reach the switch after the new session's first frames and flush an
    entry learnt from them: that MAC floods until relearnt.  The notice
    does not make P1 a lockstep participant (D47 open item 2 stays
    open).  When this switch's session goes DOWN every port goes down
    and the table is flushed; a new session is a new `SwitchPeer`
    (empty table).

    State is per instance (no module-level mutable state).  ``_lock``
    serialises the core between the reader thread (frames and partner
    RESET notices), the DOWN hook and `status`/`mac_table`/`flush_port`
    callers; it is never held across a send.

    :param transport: the switch's end of a transport.
    :param peer_id: the switch's name in the coordinator's composition.
    :param ports: the switch ports: names (``inout``) or
        ``(name, direction)``; ``in`` ports only receive, ``out`` ports
        are only egresses.
    :param host_clock: the aging and rate clock in ns.
    :param on_down: called as ``on_down(reason)`` after the switch went
        down with its session.
    :param link_options: passed to `PeerLink` (``kind``, ``auth``,
        ``caps``, ``pb``, ``clock``, heartbeat and deadline options);
        ``vclock`` and ``before_waiting`` are refused (`TypeError`) and
        so is ``caps`` with ``time.lockstep`` (`ValueError`): advisory
        only.  ``clock`` stamps only the switch's own frames (PING,
        CLOCK, BYE); a forwarded copy keeps its originator's stamp.
        Caveat: the session's advisory lateness counters (the CLOCK
        ``events_late``/``max_lateness_ns`` it reports) compare each
        received frame's originator stamp with this clock, which is
        meaningful only when the originators and the switch share one
        timeline; with the default clock (0) no frame counts late.
    The core options (``max_entries``, ``aging_ns``, ``max_frame``,
    ``rate_frames``, ``rate_window_ns``) are `ForwardingCore`'s.
    """

    # pylint: disable=too-many-instance-attributes

    def __init__(self, transport: Transport, peer_id: str,
                 ports: Iterable[Union[str, Tuple[str, str]]], *,
                 max_entries: int = DEFAULT_MAX_ENTRIES,
                 aging_ns: int = DEFAULT_AGING_NS,
                 max_frame: int = DEFAULT_MAX_FRAME,
                 rate_frames: Optional[int] = DEFAULT_RATE_FRAMES,
                 rate_window_ns: int = DEFAULT_RATE_WINDOW_NS,
                 host_clock: Optional[Callable[[], int]] = None,
                 on_down: Optional[Callable[[str], None]] = None,
                 **link_options: Any):
        # pylint: disable=too-many-arguments
        for key in ('vclock', 'before_waiting'):
            if key in link_options:
                raise TypeError(f'a switch peer takes no {key} link option '
                                f'(advisory only; D47 open item 2)')
        caps = link_options.get('caps')
        if caps is not None and 'time.lockstep' in caps:
            raise ValueError('a switch peer does not offer time.lockstep '
                             '(advisory only; D47 open item 2)')
        if host_clock is not None and not callable(host_clock):
            raise TypeError('host_clock must be callable')
        if on_down is not None and not callable(on_down):
            raise TypeError('on_down must be callable')
        self._core = ForwardingCore(
            max_entries=max_entries, aging_ns=aging_ns, max_frame=max_frame,
            rate_frames=rate_frames, rate_window_ns=rate_window_ns)
        self._host_clock = host_clock or time.monotonic_ns
        self._on_down = on_down
        self._names: List[str] = []
        self._dirs: List[str] = []
        decls = []
        for spec in ports:
            name, direction = (spec, 'inout') if isinstance(spec, str) \
                else tuple(spec)
            if direction not in _DIRECTIONS:
                raise ValueError(f'port {name!r}: direction {direction!r}')
            if name in self._names:
                raise ValueError(f'duplicate port {name!r}')
            index = len(self._names)
            self._names.append(name)
            self._dirs.append(direction)
            self._core.add_port(index)
            decls.append(Port(name, 'eth', direction,
                              event=functools.partial(self._frame, index),
                              reset=functools.partial(self._partner_reset,
                                                      index)))
        if not decls:
            raise ValueError('a switch peer needs at least one port')
        self._lock = threading.Lock()
        self._up = False        # ports brought up for this session
        self._down = False      # the session went DOWN
        # per port: partner RESET notices seen, and the last one's reason
        self._resets: List[int] = [0] * len(self._names)
        self._reset_reason: List[Optional[str]] = [None] * len(self._names)
        self.counters: Dict[str, int] = {'errors': 0}
        self.link = PeerLink(transport, peer_id, decls,
                             on_down=self._session_down, **link_options)
        self.name = peer_id

    def __repr__(self) -> str:
        return f'<SwitchPeer {self.name} {len(self._names)} ports>'

    # -- session ----------------------------------------------------------

    def start(self, timeout: float = 5.0) -> 'SwitchPeer':
        """Run the handshake (`PeerLink.start`) and bring the bound
        ports up."""
        self.link.start(timeout)
        with self._lock:
            self._bring_up()
        return self

    def close(self, reason: str = 'closed') -> None:
        """Take the session DOWN (every port down, the table flushed)."""
        self.link.close(reason)

    def bye(self, reason: str = '') -> None:
        """Send BYE and close the session."""
        self.link.bye(reason)

    @property
    def is_down(self) -> bool:
        """True once the switch's session is DOWN."""
        return self.link.is_down

    def _bring_up(self) -> None:
        """_lock held: once WELCOMEd (``bound`` is set before the reader
        serves any event), every bound port up; an egress unless it is an
        ``in`` port."""
        if self._up or self._down or not self.link.bound:
            return
        self._up = True
        for index, name in enumerate(self._names):
            if name in self.link.bound:
                self._core.set_port(index, True,
                                    sink=self._dirs[index] != 'in')

    def _session_down(self, reason: str) -> None:
        """The session's DOWN hook (any thread): every port down."""
        with self._lock:
            self._down = True
            for index in self._core.ports():
                self._core.set_port(index, False)
        if self._on_down is not None:
            self._on_down(reason)

    # -- traffic ----------------------------------------------------------

    def _frame(self, index: int, data: bytes, vtime_ns: int) -> None:
        """The ``event`` handler of switch port ``index`` (the reader
        thread): nothing escapes it."""
        try:
            self._forward(index, data, vtime_ns)
        except Exception:  # pylint: disable=broad-except
            LOG.exception('%s: forwarding a frame of port %s failed',
                          self.name, self._names[index])
            with self._lock:
                self.counters['errors'] += 1

    def _forward(self, index: int, data: bytes, vtime_ns: int) -> None:
        now = self._host_clock()
        with self._lock:
            self._bring_up()
            verdict = self._core.process(index, data, now)
        if not verdict.egress:
            return
        drop = 'dropped_flood' if verdict.flood else 'dropped'
        results: List[Tuple[int, str, int]] = []
        errors = 0
        try:
            for port in verdict.egress:
                if self._dirs[port] == 'in':
                    # a known unicast to a MAC learnt on an input-only
                    # port (the core floods to sinks only, but its
                    # unicast does not check): no copy can go out
                    # there; a plain drop, as the coordinator medium
                    # counts a target that is no sink
                    results.append((port, drop, 1))
                    continue
                try:
                    # D48: the originator's stamp, not this side's clock
                    self.link.stream_send(self._names[port], data, vtime_ns)
                except LinkDown:
                    results.append((port, drop, 1))
                except (LinkError, ValueError) as exc:
                    LOG.warning('%s: copy to port %s not sent: %s',
                                self.name, self._names[port], exc)
                    results.append((port, drop, 1))
                    errors += 1
                else:
                    results.append((port, 'tx', 1))
                    results.append((port, 'tx_bytes', len(data)))
        finally:
            # also when a later copy raised unexpectedly (`_frame` counts
            # that one): the copies already decided stay counted
            with self._lock:
                self.counters['errors'] += errors
                for port, key, n in results:
                    self._core.count(port, key, n)

    def _partner_reset(self, index: int, reason: str) -> None:
        """The ``reset`` handler of switch port ``index`` (the reader
        thread; D57, U334): the coordinator's RESET notice that the
        port's link partner went DOWN, bound a new session or reset.
        Flush the entries learnt on that port only; the port stays up
        (its partner's next frames are learnt again, until then they
        flood).  Nothing escapes (`PeerLink` contains it too)."""
        with self._lock:
            self._core.flush_port(index)
            self._resets[index] += 1
            self._reset_reason[index] = reason

    # -- control and report -----------------------------------------------

    def _index(self, port: str) -> int:
        try:
            return self._names.index(port)
        except ValueError:
            raise ValueError(f'no switch port {port!r}') from None

    def flush_port(self, port: str) -> int:
        """Remove the entries learnt on switch port ``port``; return how
        many.  A partner's DOWN, reconnect or RESET already flushes the
        port (the coordinator's notice, D57); this is for an owner that
        knows more (e.g. a partner that changed MACs while up)."""
        index = self._index(port)
        with self._lock:
            return self._core.flush_port(index)

    def status(self) -> Dict[str, Any]:
        """
        ``name``, ``mode`` (``receipt``: forwarded on receipt),
        ``clock`` of aging and rate (``host``), ``lockstep`` (always
        False: advisory only), ``up`` (the session is WELCOMEd and not
        DOWN; False before `start`), the table size and
        bounds, the ``counters`` (``errors``, ``learn_full``) and per
        switch port, by index, ``port``, ``direction``, ``up``,
        ``resets`` (partner RESET notices received, each a flush of the
        port; D57), ``reset_reason`` (the last one's reason, or None)
        and the counters of `PORT_COUNTERS`.
        """
        with self._lock:
            ports = []
            for index, name in enumerate(self._names):
                entry: Dict[str, Any] = {
                    'index': index, 'port': name,
                    'direction': self._dirs[index],
                    'up': self._core.port_up(index),
                    'resets': self._resets[index],
                    'reset_reason': self._reset_reason[index]}
                entry.update(self._core.port_counters(index))
                ports.append(entry)
            return {
                'name': self.name,
                'mode': 'receipt',
                'clock': 'host',
                'lockstep': False,
                'up': self.link.session_id is not None and
                      not self._down and not self.link.is_down,
                'entries': len(self._core),
                'max_entries': self._core.max_entries,
                'aging_ns': self._core.aging_ns,
                'counters': dict(self.counters, **self._core.counters),
                'ports': ports,
            }

    def mac_table(self) -> List[Dict[str, Any]]:
        """The learnt MACs, least recently seen first: ``mac``,
        ``index``, ``port`` and ``last_seen_ns`` (host time)."""
        with self._lock:
            return [{'mac': mac, 'index': index, 'port': self._names[index],
                     'last_seen_ns': seen}
                    for mac, index, seen in self._core.table()]
