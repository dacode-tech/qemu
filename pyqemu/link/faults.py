# SPDX-License-Identifier: GPL-2.0-or-later
"""
A fault-injecting transport wrapper for link tests (U40).

`FaultTransport` wraps any `Transport` (loopback, socketpair, a Unix
socket, TLS) and applies a list of `Fault` rules to whole frames, in
either direction:

- ``tx``: the frames this end sends, cut out of the byte stream handed
  to ``send`` (an endpoint may write several frames at once, as the
  HELLO and PORTS of a handshake; what passes goes on in one write
  unless a delay or a disconnect splits it);
- ``rx``: the frames this end reads, one frame read from the inner
  transport at a time.

Actions:

- ``drop``: the frame is not passed on;
- ``duplicate``: it is passed on twice;
- ``reorder``: it is held and passed on right after the next frame in
  the same direction (a frame still held when the stream ends or the
  transport closes is lost and logged ``held_lost``);
- ``delay``: it is passed on after ``delay`` seconds (a slow link or a
  slow peer; a tx delay holds the sender, an rx delay the reader); a
  `close` during the delay ends it, and the frame is lost (logged
  ``held_lost``);
- ``disconnect``: instead of passing it on, the inner transport is
  closed (both directions end);
- ``tamper``: the header is decoded, ``edit(env)`` changes it in place,
  and the frame is re-encoded with the same payload (a bad credential,
  say).  Needs ``pb``.  A frame whose header does not decode is never
  tampered with: it passes untouched and does not count for the rule.

A rule acts on the frames it matches: ``match`` is None (every frame),
a MsgType name (``'MSG_HELLO'``; needs ``pb``) or a predicate on the
decoded `Envelope` (needs ``pb``).  It lets the first ``skip`` matching
frames pass and acts on the next ``count`` (None: every one after
that).  The first rule that acts on a frame decides; a rule that does
not act leaves the frame to the next one.  ``log`` records every action
as ``(direction, action, MsgType name or None, seq or None)``; a
frame a reorder or a delay held when the transport closed is logged
with the action ``held_lost``.

The wrapper knows the framing (section 2) and nothing of the session:
it never renumbers ``seq``, so a dropped, repeated or reordered frame
reaches the other end exactly as a faulty stream would deliver it.  A
byte stream that stops being valid framing is passed through untouched
from that point (the receiving endpoint reports the framing fault).

Test infrastructure: the spelling is provisional and not re-exported
from `pyqemu.link`.
"""

import struct
import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

from . import wire
from .transport import Transport


ACTIONS = ('drop', 'duplicate', 'reorder', 'delay', 'disconnect', 'tamper')
DIRECTIONS = ('tx', 'rx')

_U32 = struct.Struct('<I')
_U16 = struct.Struct('<H')


@dataclass
class Fault:  # pylint: disable=too-many-instance-attributes
    """
    One rule of a `FaultTransport` (see the module docstring).

    The constructor arguments are the rule's configuration; ``seen``
    and ``acted`` are its run-time counters (not constructor arguments,
    not compared), updated by the transport under its lock.  A rule
    belongs to one transport.
    """

    action: str
    direction: str = 'tx'
    match: Union[None, str, Callable[[Any], bool]] = None
    skip: int = 0
    count: Optional[int] = 1
    delay: float = 0.0
    edit: Optional[Callable[[Any], None]] = None
    # run-time state, not configuration
    seen: int = field(default=0, init=False, compare=False)
    acted: int = field(default=0, init=False, compare=False)

    def check(self, pb: Any) -> None:
        """Raise `ValueError` for an inconsistent rule."""
        if self.action not in ACTIONS:
            raise ValueError(f'fault action {self.action!r}')
        if self.direction not in DIRECTIONS:
            raise ValueError(f'fault direction {self.direction!r}')
        if self.skip < 0 or (self.count is not None and self.count < 1):
            raise ValueError(f'fault skip {self.skip} / count {self.count}')
        if self.action == 'delay' and not self.delay > 0:
            raise ValueError('a delay fault needs delay > 0')
        if self.action == 'tamper' and not callable(self.edit):
            raise ValueError('a tamper fault needs edit')
        needs_pb = self.match is not None or self.action == 'tamper'
        if needs_pb and pb is None:
            raise ValueError('matching or tampering needs pb')
        if isinstance(self.match, str):
            pb.MsgType.Value(self.match)    # ValueError if unknown

    def _matches(self, pb: Any, env: Any) -> bool:
        if self.match is None:
            return True
        if env is None:
            return False
        if isinstance(self.match, str):
            return bool(env.type == pb.MsgType.Value(self.match))
        return bool(self.match(env))

    def take(self, pb: Any, direction: str, env: Any) -> bool:
        """Whether this rule acts on the frame; counts it."""
        if direction != self.direction or not self._matches(pb, env):
            return False
        if env is None and self.action == 'tamper':
            return False    # an undecodable frame passes untouched
        self.seen += 1
        if self.seen <= self.skip:
            return False
        if self.count is not None and self.acted >= self.count:
            return False
        self.acted += 1
        return True


class _Splitter:  # pylint: disable=too-few-public-methods
    """Cuts whole frames out of a byte stream."""

    def __init__(self) -> None:
        self.buf = bytearray()
        self.broken = False

    def feed(self, data: bytes) -> List[Tuple[bool, bytes]]:
        """``(is_frame, bytes)`` items: whole frames, or raw bytes once
        the framing is broken."""
        self.buf += data
        out: List[Tuple[bool, bytes]] = []
        while not self.broken and len(self.buf) >= 4:
            (frame_len,) = _U32.unpack_from(self.buf)
            if not 2 <= frame_len <= wire.MAX_FRAME:
                self.broken = True
                break
            if len(self.buf) < 4 + frame_len:
                break
            out.append((True, bytes(self.buf[:4 + frame_len])))
            del self.buf[:4 + frame_len]
        if self.broken and self.buf:
            out.append((False, bytes(self.buf)))
            self.buf.clear()
        return out


class FaultTransport(Transport):
    """
    ``inner`` with `Fault` rules applied (see the module docstring).

    :param inner: the transport to wrap; the wrapper owns it.
    :param faults: the rules, in priority order.
    :param pb: the schema module, for MsgType matching and tampering.
    :param private: overrides ``inner.private`` when not None (a test
        of what a coordinator accepts on a shared transport).
    """

    def __init__(self, inner: Transport, faults: List[Fault] = (),
                 pb: Any = None, private: Optional[bool] = None):
        faults = list(faults)
        for fault in faults:
            fault.check(pb)
        self.inner = inner
        self.faults = faults
        self.pb = pb
        self.kind = inner.kind
        self.identity = inner.identity
        self.private = inner.private if private is None else private
        self.log: List[Tuple[str, str, Optional[str], Optional[int]]] = []
        self._lock = threading.Lock()       # rules, log, tx state
        self._closed = threading.Event()
        self._split = {'tx': _Splitter(), 'rx': _Splitter()}
        self._held: Dict[str, List[bytes]] = {'tx': [], 'rx': []}
        self._rxbuf = bytearray()
        self._rx_eof = False

    # -- the rules -------------------------------------------------------

    def _decode(self, frame: bytes) -> Any:
        if self.pb is None:
            return None
        (hdr_len,) = _U16.unpack_from(frame, 4)
        env = self.pb.Envelope()
        try:
            env.ParseFromString(frame[6:6 + hdr_len])
        except Exception:  # pylint: disable=broad-except
            return None     # the receiver reports the framing fault
        return env

    def _name(self, env: Any) -> Optional[str]:
        return None if env is None else wire.type_name(self.pb, env)

    def _apply(self, direction: str, frame: bytes) -> Tuple[List[bytes],
                                                             float, bool]:
        """
        The frames to pass on for ``frame``, a delay before them, and
        whether to disconnect instead.  Called under ``_lock``.
        """
        env = self._decode(frame)
        held = self._held[direction]
        for fault in self.faults:
            if not fault.take(self.pb, direction, env):
                continue
            self.log.append((direction, fault.action, self._name(env),
                             None if env is None else int(env.seq)))
            if fault.action == 'drop':
                return [], 0.0, False
            if fault.action == 'disconnect':
                return [], 0.0, True
            if fault.action == 'reorder':
                held.append(frame)
                return [], 0.0, False
            if fault.action == 'duplicate':
                out = [frame, frame]
            elif fault.action == 'delay':
                return self._release(held, [frame]), fault.delay, False
            else:   # tamper
                fault.edit(env)
                payload = frame[6 + _U16.unpack_from(frame, 4)[0]:]
                out = [wire.encode(env, payload)]
            return self._release(held, out), 0.0, False
        return self._release(held, [frame]), 0.0, False

    @staticmethod
    def _release(held: List[bytes], out: List[bytes]) -> List[bytes]:
        """``out``, then the frames a reorder held back."""
        out = out + held
        held.clear()
        return out

    def _sleep(self, delay: float) -> None:
        if delay > 0:
            self._closed.wait(delay)

    def _disconnect(self) -> None:
        self._closed.set()
        self.inner.close()

    def _lost(self, direction: str, frames: List[bytes]) -> None:
        """Log ``frames`` as lost.  Called under ``_lock``."""
        for frame in frames:
            env = self._decode(frame)
            self.log.append((direction, 'held_lost', self._name(env),
                             None if env is None else int(env.seq)))

    def _end(self, direction: str) -> None:
        """The stream ended: what a reorder still holds is lost."""
        with self._lock:
            self._lost(direction, self._held[direction])
            self._held[direction].clear()

    # -- Transport -------------------------------------------------------

    def send(self, data: bytes) -> None:
        # Sends are serialized by the endpoint; the lock also keeps the
        # rules' counters consistent with an rx reader.
        with self._lock:
            items = self._split['tx'].feed(data)
            plan = []
            for is_frame, chunk in items:
                plan.append(self._apply('tx', chunk) if is_frame
                            else ([chunk], 0.0, False))
        # What one send carried goes on in one inner write unless a delay
        # or a disconnect splits it: a HELLO and PORTS written together
        # stay together, so a REFUSE after HELLO is not lost to a failed
        # PORTS write (U38).
        out: List[bytes] = []
        for i, (frames, delay, disconnect) in enumerate(plan):
            if (delay > 0 or disconnect) and out:
                self.inner.send(b''.join(out))
                out = []
            if disconnect:
                self._disconnect()
                raise BrokenPipeError('fault: disconnected')
            if delay > 0:
                self._sleep(delay)
                if self._closed.is_set():
                    with self._lock:
                        for later, _, _ in plan[i:]:
                            self._lost('tx', later)
                    raise BrokenPipeError('fault transport closed')
            out.extend(frames)
        if out:
            self.inner.send(b''.join(out))

    def read(self, n: int) -> bytes:
        while len(self._rxbuf) < n and not self._rx_eof:
            self._pull(n - len(self._rxbuf))
        out = bytes(self._rxbuf[:n])
        del self._rxbuf[:n]
        return out

    def _pull(self, want: int) -> None:
        """Read one frame from inner; once the framing is broken, the
        ``want`` bytes the reader asks for, untouched."""
        split = self._split['rx']
        if split.broken:
            chunk = self.inner.read(want)
            self._rxbuf += chunk
            if len(chunk) < want:
                self._rx_eof = True
            return
        head = self.inner.read(4)
        if len(head) < 4:
            self._rxbuf += head
            self._rx_eof = True
            self._end('rx')
            return
        (frame_len,) = _U32.unpack(head)
        if not 2 <= frame_len <= wire.MAX_FRAME:
            split.broken = True
            self._rxbuf += head
            return
        rest = self.inner.read(frame_len)
        if len(rest) < frame_len:
            self._rxbuf += head + rest
            self._rx_eof = True
            self._end('rx')
            return
        with self._lock:
            frames, delay, disconnect = self._apply('rx', head + rest)
        if disconnect:
            self._disconnect()
            self._rx_eof = True
            self._end('rx')
            return
        self._sleep(delay)
        if self._closed.is_set():
            # closed during the delay (or before): the frames are lost
            with self._lock:
                self._lost('rx', frames)
            self._rx_eof = True
            self._end('rx')
            return
        for frame in frames:
            self._rxbuf += frame

    def close(self) -> None:
        self._closed.set()
        self.inner.close()
        self._end('tx')
        self._end('rx')

    @property
    def acted(self) -> List[int]:
        """Frames each rule acted on, in rule order."""
        return [fault.acted for fault in self.faults]
