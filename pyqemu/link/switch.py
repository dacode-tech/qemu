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
"""

import collections
from typing import Dict, List, NamedTuple, Optional, Tuple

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
