# SPDX-License-Identifier: GPL-2.0-or-later
"""
The session machinery both ends of a link share.

An `Endpoint` owns one transport and one reader thread.  It numbers the
frames it sends (``seq`` from 1 per direction), checks the numbering of
the frames it receives, matches responses to requests by ``corr_id``,
enforces request deadlines and takes the session DOWN.

Threading: the reader thread decodes frames and calls `_dispatch`;
handlers in subclasses run on it.  Sends are serialized by a lock and
may come from any thread.  A request blocks its caller until the
response, an ERROR, the deadline or DOWN, so it must not be issued from
the reader thread of the same endpoint (that thread delivers the
response); `request` raises `LinkError` instead of deadlocking.

Failure rules (section 10 of interconnect-protocol.md): a duplicate
``seq`` is discarded and counted; a gap or reorder takes the link DOWN;
a framing fault closes the transport and takes the link DOWN without an
ERROR; DOWN fails every outstanding request with `LinkDown`; a response
after its deadline is discarded and counted (``stats['late']``).
"""

import collections
import logging
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import wire
from .errors import (FrameError, LinkDown, LinkError, LinkTimeout,
                     MalformedError, OversizeFrame, from_code)
from .transport import Transport


LOG = logging.getLogger(__name__)

DEFAULT_DEADLINE_MS = 5000


class _Pending:  # pylint: disable=too-few-public-methods
    __slots__ = ('event', 'env', 'payload', 'error', 'expect')

    def __init__(self, expect: Optional[str]) -> None:
        self.expect = expect          # response MsgType name, or None
        self.event = threading.Event()
        self.env: Any = None
        self.payload = b''
        self.error: Optional[Exception] = None


class Endpoint:
    """One end of one session.  Subclasses implement `_dispatch`."""

    def __init__(self, pb: Any, transport: Transport, name: str,
                 default_deadline_ms: int = DEFAULT_DEADLINE_MS,
                 clock: Optional[Callable[[], int]] = None):
        self.pb = pb
        self.name = name
        self.default_deadline_ms = default_deadline_ms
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
        self._down_hooks: List[Callable[[str], None]] = []
        self._reader = threading.Thread(target=self._run, daemon=True,
                                        name=f'link-{name}')

    # -- lifecycle --------------------------------------------------------

    def _start_reader(self) -> None:
        self._reader.start()

    @property
    def is_down(self) -> bool:
        """True once the session is DOWN."""
        return self._down.is_set()

    @property
    def down_reason(self) -> Optional[str]:
        """Why the session went DOWN, or None while it is not."""
        return self._down_reason

    def wait_down(self, timeout: Optional[float] = None) -> bool:
        """Wait until the session is DOWN; True if it is."""
        return self._down.wait(timeout)

    def join(self, timeout: Optional[float] = None) -> None:
        """Wait for the reader thread to exit (after DOWN)."""
        if self._reader.is_alive() and \
           threading.current_thread() is not self._reader:
            self._reader.join(timeout)

    def close(self, reason: str = 'closed') -> None:
        """Take the session DOWN without a BYE and wait for the reader."""
        self._go_down(reason)
        self.join(5)

    def _go_down(self, reason: str) -> None:
        with self._lock:
            if self._down.is_set():
                return
            self._down_reason = reason
            pending = list(self._pending.values())
            self._pending.clear()
            self._down.set()
        LOG.debug('%s: DOWN: %s', self.name, reason)
        self._transport.close()
        for pend in pending:
            pend.error = LinkDown(f'{self.name}: {reason}')
            pend.event.set()
        for hook in self._down_hooks:
            try:
                hook(reason)
            except Exception:  # pylint: disable=broad-except
                LOG.exception('%s: DOWN hook failed', self.name)

    # -- receive ----------------------------------------------------------

    def _run(self) -> None:
        reason = 'end of stream'
        try:
            while not self._down.is_set():
                frame = wire.decode(self.pb, self._transport.read)
                if frame is None:
                    break
                env, payload = frame
                self.stats['rx'] += 1
                if env.seq <= self._rx_seq:
                    self.stats['duplicate'] += 1
                    continue
                if env.seq != self._rx_seq + 1:
                    reason = f'seq gap: {env.seq} after {self._rx_seq}'
                    break
                self._rx_seq = env.seq
                try:
                    self._dispatch(env, payload)
                except OversizeFrame as exc:
                    # an answer this side built is over a cap: a local
                    # bug or a relay limit, never the sender's fault
                    self.stats['oversize'] += 1
                    LOG.error('%s: not sent: %s', self.name, exc)
        except FrameError as exc:
            self.stats['framing'] += 1
            reason = f'framing fault: {exc}'
        except LinkDown as exc:
            reason = str(exc)
        except OSError as exc:
            reason = f'transport: {exc}'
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

    # -- send -------------------------------------------------------------

    def send(self, env: Any, payload: bytes = b'') -> None:
        """
        Stamp ``seq`` and send one frame.

        :raise LinkDown: the session is DOWN or the transport failed.
        :raise OversizeFrame: the frame exceeds a cap; nothing is sent.
        """
        with self._send_lock:
            if self._down.is_set():
                raise LinkDown(f'{self.name}: {self._down_reason}')
            env.seq = self._tx_seq + 1
            frame = wire.encode(env, payload)
            try:
                self._transport.send(frame)
            except OSError as exc:
                failed = exc
            else:
                self._tx_seq = env.seq
                self.stats['tx'] += 1
                return
        self._go_down(f'transport: {failed}')
        raise LinkDown(f'{self.name}: transport: {failed}')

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
