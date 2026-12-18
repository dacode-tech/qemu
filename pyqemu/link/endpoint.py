# SPDX-License-Identifier: GPL-2.0-or-later
"""
The session machinery both ends of a link share.

An `Endpoint` owns one transport and one reader thread.  It numbers the
frames it sends (``seq`` from 1 per direction), checks the numbering of
the frames it receives, matches responses to requests by ``corr_id``,
enforces request deadlines, runs the heartbeat and takes the session
DOWN.

Threading: the reader thread decodes frames and calls `_dispatch`;
handlers in subclasses run on it.  Sends are serialized by a lock and
may come from any thread.  A request blocks its caller until the
response, an ERROR, the deadline or DOWN, so it must not be issued from
the reader thread of the same endpoint (that thread delivers the
response); `request` raises `LinkError` instead of deadlocking.

A queued endpoint (the coordinator's sessions) never blocks a sender:
`send` stamps and encodes the frame and appends it to a send queue that
a writer thread drains.  The queue is bounded by ``max_backlog`` bytes;
a send past it takes the session DOWN (its peer does not read).  The
coordinator checks `backlog` against a lower limit before it relays
anything (backpressure, see coordinator.py).

A housekeeping thread sleeps until the earliest scheduled check (`_delay`;
it is woken early when the schedule changes) and runs `_tick`.  The
heartbeat starts once the session is up (`_arm`); before that the
handshake has its own timeout.  Heartbeat rule (section 10 of
interconnect-protocol.md, U38): every ``heartbeat_ms`` the endpoint sends
a PING, and it takes the session DOWN as soon as no frame of any kind
(PONG or other traffic) has been received for ``heartbeat_ms *
heartbeat_misses`` milliseconds (default 1000 ms x 3).  ``heartbeat_ms
= 0`` disables the heartbeat.  The thread that checks never writes to
the transport: a queued endpoint queues its PING, an unqueued one (a
peer) hands it to a pinger thread, which skips it
(``stats['ping_skipped']``) if another thread holds the send lock or the
previous PING is still being written.  So a send blocked on a peer that
does not read (an application's or a PING's) cannot stop the idle
check, and the DOWN it takes closes the transport, which releases the
blocked send.  Time the reader spends in a handler
does not count: the end of a dispatch restarts the idle clock, so a
slow handler does not take its own session DOWN (the housekeeping
thread keeps PINGing, so the other end sees traffic).

Failure rules (section 10): a duplicate ``seq`` is discarded and
counted; a gap or reorder takes the link DOWN; a framing fault closes
the transport and takes the link DOWN without an ERROR; DOWN fails every
outstanding request with `LinkDown`; a response after its deadline is
discarded and counted (``stats['late']``).  A PONG nobody waits for (a
heartbeat's) is counted in ``stats['pong']``.
"""

import collections
import logging
import ssl
import threading
import time
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple

from . import wire
from .errors import (FrameError, LinkDown, LinkError, LinkTimeout,
                     MalformedError, OversizeFrame, from_code)
from .transport import Transport


LOG = logging.getLogger(__name__)

DEFAULT_DEADLINE_MS = 5000
DEFAULT_HEARTBEAT_MS = 1000
DEFAULT_HEARTBEAT_MISSES = 3
# How long DOWN waits for a queued endpoint's writer to flush (a REFUSE
# or BYE) before it closes the transport.
LINGER_S = 0.25


class _Pending:  # pylint: disable=too-few-public-methods
    __slots__ = ('event', 'env', 'payload', 'error', 'expect')

    def __init__(self, expect: Optional[str]) -> None:
        self.expect = expect          # response MsgType name, or None
        self.event = threading.Event()
        self.env: Any = None
        self.payload = b''
        self.error: Optional[Exception] = None


def check_heartbeat(heartbeat_ms: int, misses: int) -> None:
    """Validate a heartbeat configuration (`ValueError`)."""
    if not isinstance(heartbeat_ms, int) or heartbeat_ms < 0:
        raise ValueError(f'heartbeat_ms {heartbeat_ms!r}')
    if not isinstance(misses, int) or misses < 1:
        raise ValueError(f'heartbeat_misses {misses!r}')


class Endpoint:
    """One end of one session.  Subclasses implement `_dispatch`."""

    # pylint: disable=too-many-instance-attributes

    def __init__(self, pb: Any, transport: Transport, name: str,
                 default_deadline_ms: int = DEFAULT_DEADLINE_MS,
                 clock: Optional[Callable[[], int]] = None, *,
                 heartbeat_ms: int = 0,
                 heartbeat_misses: int = DEFAULT_HEARTBEAT_MISSES,
                 max_backlog: Optional[int] = None):
        check_heartbeat(heartbeat_ms, heartbeat_misses)
        self.pb = pb
        self.name = name
        self.default_deadline_ms = default_deadline_ms
        self.heartbeat_ms = heartbeat_ms
        self.heartbeat_misses = heartbeat_misses
        self.clock = clock or (lambda: 0)
        self.stats: Dict[str, int] = collections.Counter()
        self._transport = transport
        self._send_lock = threading.Lock()
        self._lock = threading.Lock()
        self._tx_seq = 0
        self._rx_seq = 0
        self._next_corr = 0
        self._pending: Dict[int, _Pending] = {}
        self._down = threading.Event()
        self._down_reason: Optional[str] = None
        self._down_exc: Optional[BaseException] = None
        self._down_hooks: List[Callable[[str], None]] = []
        self._last_rx = time.monotonic()
        self._up = False        # heartbeat armed (`_arm`)
        self._next_ping = 0.0
        self._wake = threading.Event()  # reschedule the housekeeping
        self._ping_due = threading.Event()  # for the pinger thread
        self._dispatching = False   # the reader is in `_dispatch`
        self._reader = threading.Thread(target=self._run, daemon=True,
                                        name=f'link-{name}')
        self._threads = [self._reader,
                         threading.Thread(target=self._housekeep,
                                          daemon=True,
                                          name=f'link-{name}-tick')]
        # The send queue of a queued endpoint (max_backlog not None).
        self._queued = max_backlog is not None
        self._max_backlog = max_backlog or 0
        self._txq: Deque[bytes] = collections.deque()
        self._backlog = 0
        self._txcond = threading.Condition(self._send_lock)
        if self._queued:
            self._threads.append(threading.Thread(
                target=self._write, daemon=True, name=f'link-{name}-tx'))
        elif heartbeat_ms:
            self._threads.append(threading.Thread(
                target=self._pinger, daemon=True, name=f'link-{name}-ping'))

    # -- lifecycle --------------------------------------------------------

    def _start_reader(self) -> None:
        # the reader last: it may need the writer at its first frame
        for thread in reversed(self._threads):
            thread.start()

    def _arm(self) -> None:
        """The session is up (WELCOME sent or received): the heartbeat
        starts counting from now."""
        now = time.monotonic()
        self._last_rx = now
        self._next_ping = now + self.heartbeat_ms / 1000
        self._up = True
        self._wake.set()

    @property
    def is_down(self) -> bool:
        """True once the session is DOWN."""
        return self._down.is_set()

    @property
    def down_reason(self) -> Optional[str]:
        """Why the session went DOWN, or None while it is not."""
        return self._down_reason

    @property
    def backlog(self) -> int:
        """Bytes in the send queue not yet written (queued endpoints)."""
        return self._backlog

    def wait_down(self, timeout: Optional[float] = None) -> bool:
        """Wait until the session is DOWN; True if it is."""
        return self._down.wait(timeout)

    def join(self, timeout: Optional[float] = None) -> None:
        """Wait for the endpoint's threads to exit (after DOWN)."""
        end = None if timeout is None else time.monotonic() + timeout
        for thread in self._threads:
            if thread.is_alive() and thread is not threading.current_thread():
                thread.join(None if end is None
                            else max(0.0, end - time.monotonic()))

    def close(self, reason: str = 'closed') -> None:
        """Take the session DOWN without a BYE and wait for its threads."""
        self._go_down(reason)
        self.join(5)

    def _go_down(self, reason: str, flush: bool = True) -> None:
        with self._lock:
            if self._down.is_set():
                return
            self._down_reason = reason
            pending = list(self._pending.values())
            self._pending.clear()
            self._down.set()
        LOG.debug('%s: DOWN: %s', self.name, reason)
        self._wake.set()
        self._ping_due.set()
        if self._queued:
            self._flush(flush)
        self._transport.close()
        for pend in pending:
            pend.error = LinkDown(f'{self.name}: {reason}')
            pend.event.set()
        for hook in self._down_hooks:
            try:
                hook(reason)
            except Exception:  # pylint: disable=broad-except
                LOG.exception('%s: DOWN hook failed', self.name)

    def _flush(self, flush: bool) -> None:
        """Let the writer drain the queue for up to LINGER_S (unless
        ``flush`` is false or this is the writer), then drop the rest."""
        end = time.monotonic() + LINGER_S
        with self._send_lock:
            self._txcond.notify_all()
            writer = self._threads[-1]
            if flush and writer is not threading.current_thread():
                while self._txq and writer.is_alive():
                    left = end - time.monotonic()
                    if left <= 0:
                        break
                    self._txcond.wait(left)
            if self._txq:
                self.stats['unsent'] += len(self._txq)
            self._txq.clear()
            self._backlog = 0

    # -- receive ----------------------------------------------------------

    def _run(self) -> None:
        reason = 'end of stream'
        try:
            while not self._down.is_set():
                frame = wire.decode(self.pb, self._transport.read)
                if frame is None:
                    break
                env, payload = frame
                self._last_rx = time.monotonic()
                self.stats['rx'] += 1
                if env.seq <= self._rx_seq:
                    self.stats['duplicate'] += 1
                    continue
                if env.seq != self._rx_seq + 1:
                    reason = f'seq gap: {env.seq} after {self._rx_seq}'
                    break
                self._rx_seq = env.seq
                self._dispatching = True
                try:
                    self._dispatch(env, payload)
                except OversizeFrame as exc:
                    # an answer this side built is over a cap: a local
                    # bug or a relay limit, never the sender's fault
                    self.stats['oversize'] += 1
                    LOG.error('%s: not sent: %s', self.name, exc)
                finally:
                    # time in a handler is not silence of the other end
                    self._last_rx = time.monotonic()
                    self._dispatching = False
        except FrameError as exc:
            self.stats['framing'] += 1
            reason = f'framing fault: {exc}'
        except LinkDown as exc:
            reason = str(exc)
        except OSError as exc:
            self._down_exc = exc
            prefix = 'tls' if isinstance(exc, ssl.SSLError) else 'transport'
            reason = f'{prefix}: {exc}'
        except Exception as exc:  # pylint: disable=broad-except
            # A bug in a dispatch path: never leave a half-dead session.
            LOG.exception('%s: reader failed', self.name)
            reason = f'internal: {exc!r}'
        self._go_down(reason)

    def _dispatch(self, env: Any, payload: bytes) -> None:
        raise NotImplementedError

    def _complete(self, env: Any, payload: bytes) -> None:
        """Deliver a response or ERROR to the waiting request."""
        with self._lock:
            pend = self._pending.pop(env.corr_id, None)
        if pend is None:
            if env.type == self.pb.MSG_PONG:
                self.stats['pong'] += 1     # a heartbeat's
            else:
                self.stats['late'] += 1
            return
        if env.type == self.pb.MSG_ERROR:
            pend.error = from_code(code_name(self.pb, env.error.code),
                                   env.error.detail)
        elif pend.expect is not None and \
                wire.type_name(self.pb, env) != pend.expect:
            self.stats['wrong_response'] += 1
            pend.error = MalformedError(
                f'{wire.type_name(self.pb, env) or env.type} answers a '
                f'request that expects {pend.expect}')
        else:
            pend.env = env
            pend.payload = payload
        pend.event.set()

    # -- housekeeping -----------------------------------------------------

    def _housekeeping(self) -> bool:
        """Whether this endpoint has housekeeping work at all."""
        return self.heartbeat_ms > 0

    def _delay(self) -> Optional[float]:
        """Seconds to the next scheduled check, or None for none."""
        if not self.heartbeat_ms or not self._up:
            return None
        now = time.monotonic()
        period = self.heartbeat_ms / 1000
        check = self._last_rx + period * self.heartbeat_misses
        if self._dispatching:
            check = now + period
        return min(self._next_ping, check) - now

    def _housekeep(self) -> None:
        if not self._housekeeping():
            return
        while not self._down.is_set():
            delay = self._delay()
            self._wake.wait(None if delay is None else max(delay, 0.0))
            # a wake after this clear is not lost: _delay rereads the
            # schedule before the next wait
            self._wake.clear()
            if self._down.is_set():
                return
            try:
                self._tick()
            except LinkDown:
                return
            except Exception:  # pylint: disable=broad-except
                LOG.exception('%s: housekeeping failed', self.name)

    def _tick(self) -> None:
        """The heartbeat's checks (see the module docstring)."""
        if not self.heartbeat_ms or not self._up:
            return
        now = time.monotonic()
        window = self.heartbeat_ms * self.heartbeat_misses / 1000
        # _dispatching first: the reader updates _last_rx before it
        # clears _dispatching, so a dispatch that just ended is seen
        busy = self._dispatching
        idle = now - self._last_rx
        if not busy and idle >= window:
            self.stats['heartbeat_down'] += 1
            self._go_down(f'heartbeat: no frame received for {idle:.3f} s '
                          f'({self.heartbeat_misses} x '
                          f'{self.heartbeat_ms} ms)', flush=False)
            raise LinkDown(self._down_reason or 'heartbeat')
        if now < self._next_ping:
            return
        self._next_ping = now + self.heartbeat_ms / 1000
        if self._queued:
            # the send lock of a queued endpoint is held only for queue
            # operations, never across a transport write: wait for it
            self._ping(blocking=True)
        elif self._ping_due.is_set():
            self.stats['ping_skipped'] += 1     # the pinger is stuck
        else:
            self._ping_due.set()

    def _ping(self, blocking: bool = False) -> None:
        """Send one heartbeat PING; unless ``blocking``, skip it if the
        send lock is busy."""
        corr = self._alloc_corr()
        env = wire.make(self.pb, 'MSG_PING', corr_id=corr,
                        vtime_ns=self.clock())
        env.ping.nonce = corr
        if self.send_frames([(env, b'')], blocking=blocking):
            self.stats['ping'] += 1
        else:
            self.stats['ping_skipped'] += 1

    def _pinger(self) -> None:
        """The PING writer of an unqueued endpoint; may block in the
        transport, which only DOWN releases."""
        # DOWN sets _down before _ping_due, so the loop test after a
        # clear sees a DOWN whose wake the clear swallowed
        while not self._down.is_set():
            self._ping_due.wait()
            if self._down.is_set():
                return
            try:
                self._ping()
            except LinkDown:
                return
            finally:
                self._ping_due.clear()

    def _alloc_corr(self) -> int:
        """A fresh corr_id of this session's requests."""
        with self._lock:
            self._next_corr += 1
            return self._next_corr

    # -- send -------------------------------------------------------------

    def send(self, env: Any, payload: bytes = b'') -> None:
        """
        Stamp ``seq`` and send one frame (a queued endpoint: queue it).

        :raise LinkDown: the session is DOWN, the transport failed, or
            the send queue overflowed.
        :raise OversizeFrame: the frame exceeds a cap; nothing is sent.
        """
        self.send_frames([(env, payload)])

    def send_frames(self, frames: List[Tuple[Any, bytes]],
                    blocking: bool = True) -> bool:
        """
        Stamp and send several frames in one transport write (the
        handshake: so a REFUSE after HELLO cannot fail the PORTS write
        before the REFUSE is read).  Raises as `send`; on
        `OversizeFrame` nothing is sent.

        :param blocking: False: return False at once, sending nothing,
            if another thread holds the send lock.
        :return: True once sent (queued).
        """
        # released in the finally below
        # pylint: disable-next=consider-using-with
        if not self._send_lock.acquire(blocking=blocking):
            return False
        try:
            if self._down.is_set():
                raise LinkDown(f'{self.name}: {self._down_reason}')
            seq = self._tx_seq
            data = []
            for env, payload in frames:
                seq += 1
                env.seq = seq
                data.append(wire.encode(env, payload))
            frame = b''.join(data)
            if self._queued:
                if self._backlog + len(frame) <= self._max_backlog:
                    self._txq.append(frame)
                    self._backlog += len(frame)
                    self._tx_seq = seq
                    self.stats['tx'] += len(frames)
                    self._txcond.notify_all()
                    return True
                failed = f'send queue over {self._max_backlog} bytes'
            else:
                try:
                    self._transport.send(frame)
                except OSError as exc:
                    failed = f'transport: {exc}'
                else:
                    self._tx_seq = seq
                    self.stats['tx'] += len(frames)
                    return True
        finally:
            self._send_lock.release()
        self._go_down(failed, flush=False)
        raise LinkDown(f'{self.name}: {failed}')

    def _write(self) -> None:
        """The writer thread of a queued endpoint."""
        while True:
            with self._send_lock:
                while not self._txq and not self._down.is_set():
                    self._txcond.wait()
                if not self._txq:
                    self._txcond.notify_all()
                    return
                frame = self._txq[0]
            try:
                self._transport.send(frame)
            except OSError as exc:
                with self._send_lock:
                    self._txq.clear()
                    self._backlog = 0
                    self._txcond.notify_all()
                self._go_down(f'transport: {exc}', flush=False)
                return
            with self._send_lock:
                if self._txq and self._txq[0] is frame:
                    self._txq.popleft()
                    self._backlog -= len(frame)
                if not self._txq:
                    self._txcond.notify_all()

    def send_error(self, req: Any, code: str, detail: str) -> None:
        """Answer request ``req`` with ERROR{code, detail}."""
        env = wire.make(self.pb, 'MSG_ERROR', corr_id=req.corr_id,
                        port=req.port, vtime_ns=self.clock())
        env.error.code = code_value(self.pb, code)
        env.error.detail = wire.detail(detail)
        self.stats['error_tx'] += 1
        try:
            self.send(env)
        except LinkDown:
            pass

    def request(self, env: Any, payload: bytes = b'',
                deadline_ms: Optional[int] = None) -> Tuple[Any, bytes]:
        """
        Send a request and wait for its response.

        :return: ``(response envelope, payload)``; for a request type of
            v1 the response has the type `wire.RESPONSE` names.
        :raise RemoteError: the peer answered ERROR (the subclass of its
            code), `LinkTimeout` when the deadline expired locally, or
            `MalformedError` for a response of the wrong type.
        :raise LinkDown: the session went DOWN first.
        """
        if threading.current_thread() is self._reader:
            raise LinkError(f'{self.name}: a request from the link '
                            f'thread would deadlock')
        if deadline_ms is None or deadline_ms <= 0:
            deadline_ms = self.default_deadline_ms
        pend = _Pending(wire.RESPONSE.get(wire.type_name(self.pb, env) or ''))
        with self._lock:
            if self._down.is_set():
                raise LinkDown(f'{self.name}: {self._down_reason}')
            self._next_corr += 1
            corr = self._next_corr
            self._pending[corr] = pend
        env.corr_id = corr
        env.deadline_ms = deadline_ms
        try:
            self.send(env, payload)
        except BaseException:
            with self._lock:
                self._pending.pop(corr, None)
            raise
        if not pend.event.wait(deadline_ms / 1000):
            with self._lock:
                expired = self._pending.pop(corr, None) is pend
            if expired:
                self.stats['timeout'] += 1
                raise LinkTimeout(f'no answer in {deadline_ms} ms')
            pend.event.wait()   # completed while the deadline expired
        if pend.error is not None:
            raise pend.error
        return pend.env, pend.payload


def code_value(pb: Any, name: str) -> int:
    """
    The ErrorCode value of ``name``.  ``ERR_<n>`` (a code outside v1, as
    `code_name` spells it) keeps its number, since proto3 enums are open;
    any other unknown name becomes ``ERR_INTERNAL``.
    """
    try:
        return int(pb.ErrorCode.Value(name))
    except ValueError:
        pass
    number = name[4:] if name.startswith('ERR_') else ''
    if number.isdigit() and 0 < int(number) < 2 ** 31:
        return int(number)
    return int(pb.ERR_INTERNAL)


def code_name(pb: Any, code: int) -> str:
    """The ErrorCode name of ``code``; a value outside v1 is kept as a
    number (an additive minor may add codes)."""
    try:
        return str(pb.ErrorCode.Name(code))
    except ValueError:
        return f'ERR_{code}'


def monotonic_deadline(deadline_ms: int) -> float:
    """The monotonic instant ``deadline_ms`` from now."""
    return time.monotonic() + deadline_ms / 1000
