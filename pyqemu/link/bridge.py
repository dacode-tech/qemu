# SPDX-License-Identifier: GPL-2.0-or-later
"""
A foreign-simulator peer of the link (U39): a layer-3 adapter of
.agents/knowledge/patterns/interconnect-protocol.md.

`SimBridge` maps the ports of one simulator (a `Simulator`: a register
file, memories, interrupt and GPIO lines) onto the link.  It is a thin
layer over `PeerLink` with ``kind='foreign'``: the session (handshake,
WELCOME checks, ``seq``, heartbeat, the advisory CLOCK, ERROR mapping,
BYE, DOWN, TLS errors) is `PeerLink`'s, and the bridge supplies its
`Port` handlers and sends the simulator's output edges.  Section 1 of
the note makes the `Link` API optional for a foreign peer that runs in
process with Python; the user chose it for this in-process Python
adapter (U39 review).  A simulator outside Python (a C shim next to
Verilator) still implements the wire contract itself.  On the link the
bridge is a ``PEER_FOREIGN`` peer like any other; the machine model and
the coordinator have no special case for it.

What it serves (capabilities ``port.mmio``, ``port.mem``,
``port.gpio``, ``port.irq``, version 1; never ``port.stream`` or
``time.lockstep``):

======  =========  ================================================
kind    direction  simulator side
======  =========  ================================================
mmio    in         ``mmio_read(port, addr, size) -> int``,
                   ``mmio_write(port, addr, size, value)``
mem     in         ``mem_read(port, addr, length) -> bytes``,
                   ``mem_write(port, addr, data)``
gpio,   in         ``line_in(port, line, level)``
irq     out        the simulator calls ``emit(port, line, level)``
        inout      both
======  =========  ================================================

Rules:

- Every simulator call runs under the bridge's simulator lock: a served
  request or event on the link's reader thread, or `SimBridge.drive`
  from any other thread (advancing time, stepping a model).
- ``emit`` records an edge stamped with ``now()``; the bridge sends the
  call's edges before it releases the simulator lock, in the order
  emitted.  So edges leave in simulator order whatever thread ran the
  call, and a served write's edges leave before the write's response
  (`PeerLink` sends that after the handler returns).
- The ``clock`` of the `PeerLink` (the ``vtime_ns`` of PONGs, PINGs,
  CLOCKs, responses) is the simulator time cached after each call; it
  never waits for the simulator lock, so a long simulator call does not
  hold back the heartbeat.
- A received line event is applied on receipt; the handler returns the
  cached time after ``line_in``, against which `PeerLink` times it
  (D46).
- Exceptions follow `PeerLink`: a `RemoteError` subclass answers with
  its code (a code outside v1 keeps its number), a `LinkDown` with
  ``ERR_CLOSED``, anything else ``ERR_INTERNAL``; an event's failure is
  dropped and counted.

The bridge never initiates mmio/mem requests.  The spelling of this
module is provisional (U39; not re-exported from `pyqemu.link`).
"""

import collections
import logging
import threading
from typing import (Any, Callable, Dict, Iterable, List, NamedTuple,
                    Optional, Tuple)

from .errors import LinkDown, UnknownPortError, UnsupportedError
from .peer import PeerLink, Port


LOG = logging.getLogger(__name__)

# What the bridge serves; never time.lockstep or port.stream.
BRIDGE_CAPS: Dict[str, int] = {
    'port.mmio': 1,
    'port.mem': 1,
    'port.gpio': 1,
    'port.irq': 1,
}
_LINE_KINDS = ('gpio', 'irq')
_KINDS = ('mmio', 'mem') + _LINE_KINDS
_DIRS = ('in', 'out', 'inout')


def _as_vtime(value: Any) -> int:
    """A simulator time as a uint64; anything else is 0 (unclocked)."""
    if isinstance(value, int) and not isinstance(value, bool) and \
       0 <= value < 1 << 64:
        return value
    return 0


class SimPort(NamedTuple):
    """
    One simulator port as declared on the link.

    ``kind`` is ``mmio``, ``mem``, ``gpio`` or ``irq``; ``direction``
    ``in``, ``out`` or ``inout`` (mmio and mem only ``in``: the bridge
    serves requests, it does not initiate them); ``width`` is the line
    count (1 .. 2**32-1) of a gpio/irq port and 0 otherwise.
    """
    name: str
    kind: str
    direction: str
    width: int = 0

    def check(self) -> None:
        """`ValueError` unless the bridge can serve this port."""
        if not isinstance(self.name, str) or not self.name:
            raise ValueError(f'port name {self.name!r}')
        if self.kind not in _KINDS:
            raise ValueError(f'port {self.name}: kind {self.kind!r} is not '
                             f'served by the bridge')
        if self.direction not in _DIRS:
            raise ValueError(f'port {self.name}: direction '
                             f'{self.direction!r}')
        width_ok = isinstance(self.width, int) and \
            not isinstance(self.width, bool)
        if self.kind in _LINE_KINDS:
            width_ok = width_ok and 0 < self.width <= 0xffffffff
        else:
            width_ok = width_ok and self.width == 0
        if not width_ok:
            raise ValueError(f'port {self.name}: width {self.width!r} for '
                             f'a {self.kind} port')
        if self.kind not in _LINE_KINDS and self.direction != 'in':
            raise ValueError(f'port {self.name}: a {self.kind} port of the '
                             f'bridge is a target ("in")')

    @property
    def source(self) -> bool:
        """Sends events."""
        return self.direction in ('out', 'inout')


class Simulator:
    """
    The simulator side of a `SimBridge`.  Override what the ports need;
    the defaults answer ``ERR_UNSUPPORTED``.  Raise a `RemoteError`
    subclass (e.g. `BusError`) to answer a request with that code.
    Every method runs under the bridge's simulator lock.
    """

    def bind(self, emit: Callable[[str, int, bool], None]) -> None:
        """Called once by the bridge: ``emit(port, line, level)`` records
        an output edge of a gpio/irq port, stamped with `now`.  Call it
        only from inside a bridge call (a handler or `SimBridge.drive`);
        an edge recorded elsewhere waits for the next call."""

    def now(self) -> int:
        """The simulator's virtual time in ns (0: unclocked)."""
        return 0

    def mmio_read(self, port: str, addr: int, size: int) -> int:
        raise UnsupportedError(f'{port}: no mmio read')

    def mmio_write(self, port: str, addr: int, size: int,
                   value: int) -> None:
        raise UnsupportedError(f'{port}: no mmio write')

    def mem_read(self, port: str, addr: int, length: int) -> bytes:
        raise UnsupportedError(f'{port}: no mem read')

    def mem_write(self, port: str, addr: int, data: bytes) -> None:
        raise UnsupportedError(f'{port}: no mem write')

    def line_in(self, port: str, line: int, level: bool) -> None:
        """A received GPIO_LEVEL or IRQ event (``line`` < width)."""


class SimBridge:
    """
    One simulator's session with the coordinator, over a `PeerLink`.

    :param transport: the bridge's end of a link transport.
    :param peer_id: the peer's name in the coordinator's composition.
    :param sim: the `Simulator`.
    :param ports: its `SimPort` declarations (unique names).
    :param auth, pb, heartbeat_ms, heartbeat_misses: as `PeerLink`.

    ``link`` is the `PeerLink` (its ``stats`` hold the session counters);
    ``stats`` here counts the edges: ``emitted`` (sent), ``unbound``
    (the session not up yet, or the port not linked) and ``unsent`` (the
    session DOWN).
    """

    # pylint: disable=too-many-instance-attributes

    def __init__(self, transport: Any, peer_id: str, sim: Simulator,
                 ports: Iterable[SimPort], *,
                 auth: Tuple[str, bytes] = ('none', b''), pb: Any = None,
                 heartbeat_ms: int = 1000, heartbeat_misses: int = 3):
        self.sim = sim
        self.ports: Dict[str, SimPort] = {}
        for port in ports:
            if not isinstance(port, SimPort):
                raise TypeError(f'{port!r} is not a SimPort')
            port.check()
            if port.name in self.ports:
                raise ValueError(f'duplicate port {port.name}')
            self.ports[port.name] = port
        self.stats: Dict[str, int] = collections.Counter()
        self._sim_lock = threading.RLock()
        self._edges: List[Tuple[str, int, bool, int]] = []
        self._started = False
        self._vtime = _as_vtime(sim.now())
        self.link = PeerLink(
            transport, peer_id, [self._port(p) for p in self.ports.values()],
            kind='foreign', auth=auth, caps=dict(BRIDGE_CAPS), pb=pb,
            clock=self._clock, heartbeat_ms=heartbeat_ms,
            heartbeat_misses=heartbeat_misses)
        sim.bind(self._emit)

    # -- the link's view --------------------------------------------------

    def _clock(self) -> int:
        """The cached simulator time; never waits for the simulator."""
        return self._vtime

    def _port(self, port: SimPort) -> Port:
        name = port.name
        if port.kind == 'mmio':
            return Port(name, 'mmio', 'in',
                        read=lambda addr, size: self._call(
                            self.sim.mmio_read, name, addr, size),
                        write=lambda addr, size, value: self._call(
                            self.sim.mmio_write, name, addr, size, value))
        if port.kind == 'mem':
            return Port(name, 'mem', 'in',
                        read=lambda addr, length: self._call(
                            self.sim.mem_read, name, addr, length),
                        write=lambda addr, data: self._call(
                            self.sim.mem_write, name, addr, data))
        event = None
        if port.direction in ('in', 'inout'):
            def event(line: int, level: bool, vtime_ns: int) -> int:
                # pylint: disable=unused-argument
                self._call(self.sim.line_in, name, line, level)
                return self._vtime      # the application time (D46)
        return Port(name, port.kind, port.direction, port.width,
                    event=event)

    # -- session ----------------------------------------------------------

    @property
    def peer_id(self) -> str:
        """The peer's name in the composition."""
        return self.link.peer_id

    @property
    def bound(self) -> Dict[str, int]:
        """Port name -> bound id, once WELCOMEd."""
        return self.link.bound

    @property
    def caps(self) -> Dict[str, int]:
        """The negotiated capabilities."""
        return self.link.caps

    @property
    def is_down(self) -> bool:
        """True once the session is DOWN."""
        return self.link.is_down

    @property
    def down_reason(self) -> Optional[str]:
        """Why the session went DOWN, or None."""
        return self.link.down_reason

    def start(self, timeout: float = 5.0) -> 'SimBridge':
        """Run the handshake; raises as `PeerLink.start`."""
        self._started = True
        self.link.start(timeout)
        return self

    def wait_down(self, timeout: Optional[float] = None) -> bool:
        """Wait until the session is DOWN; True if it is."""
        return self.link.wait_down(timeout)

    def bye(self, reason: str = '') -> None:
        """Send BYE and close; an unstarted bridge only closes (no frame
        before HELLO)."""
        if not self._started or self.link.is_down:
            self.close(f'bye: {reason}')
            return
        try:
            self.link.bye(reason)
        except LinkDown:
            pass

    def close(self, reason: str = 'closed') -> None:
        """Take the session DOWN (no BYE) and join its threads."""
        self.link.close(reason)

    def notify_reset(self, reason: str = '') -> None:
        """Send the RESET notice (this side's port state was reset)."""
        self.link.notify_reset(reason)

    def drive(self, fn: Callable[..., Any], *args: Any) -> Any:
        """
        Run ``fn(*args)`` under the simulator lock and send the edges it
        emitted before the lock is released.
        """
        return self._call(fn, *args)

    # -- simulator calls --------------------------------------------------

    def _call(self, fn: Callable[..., Any], *args: Any) -> Any:
        with self._sim_lock:
            try:
                return fn(*args)
            finally:
                # a failing now() must neither replace the call's own
                # exception nor keep its edges back
                try:
                    self._vtime = _as_vtime(self.sim.now())
                except Exception:  # pylint: disable=broad-except
                    LOG.exception('%s: now() failed; time kept at %d',
                                  self.link.peer_id, self._vtime)
                self._send_edges()

    def _emit(self, port: str, line: int, level: bool) -> None:
        """The simulator's output edge; recorded, sent by `_call`."""
        decl = self.ports.get(port)
        if decl is None or decl.kind not in _LINE_KINDS or not decl.source:
            raise ValueError(f'{port} is not an output line port')
        if isinstance(line, bool) or not isinstance(line, int) or \
           not 0 <= line < decl.width:
            raise ValueError(f'line {line!r} of a {decl.width}-line port')
        with self._sim_lock:
            self._edges.append((port, line, bool(level),
                                _as_vtime(self.sim.now())))

    def _send_edges(self) -> None:
        """Send the recorded edges in order (under the simulator lock)."""
        edges, self._edges = self._edges, []
        for port, line, level, vtime in edges:
            if not self._started or port not in self.link.bound:
                self.stats['unbound'] += 1
                continue
            try:
                self.link.set_level(port, line, level, vtime_ns=vtime)
            except LinkDown:
                self.stats['unsent'] += 1
            except UnknownPortError:
                self.stats['unbound'] += 1
            else:
                self.stats['emitted'] += 1
