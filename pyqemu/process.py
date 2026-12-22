# SPDX-License-Identifier: GPL-2.0-or-later
"""
One machine per subprocess, controlled over QMP.

A `MachineProcess` is one machine component: one QEMU process with its
own QMP connection.  QMP is the control channel of a QEMU child machine
(launch, stop, reset, queries); the D6 link carries inter-instance data,
ports, IRQs and time beside it and does not replace it (D6 R2, U101).

Invariants:

- Machine lifetime is process lifetime.  Nothing in the coordinator
  refers to memory inside a machine; all interaction is QMP messages.
- The child is started with fork+exec (`subprocess.Popen`) on the
  thread that calls `start`.  The coordinator must not have loaded
  ``qemu._qemu_<target>``, because that module installs atfork handlers
  and threads; `start` refuses to launch if it has.
- Each machine has a private QMP socket: a socketpair whose child end
  is passed to QEMU (and only to it) and closed in the parent after
  launch.
- Each machine has a private temporary directory for its log; it is
  removed when the process is reaped.
- `start` is bounded: if QEMU does not complete the QMP greeting within
  ``launch_timeout`` seconds (e.g. a ``server=on,wait=on`` chardev
  blocks it), the process is killed and `LaunchError` is raised.
- `stop` always reaps the process.  A failed graceful shutdown falls
  back to SIGKILL and is reported as `MachineError` after the kill; a
  process that exits on its own while being stopped is not a failure.

QMP client (U101):

- The client is the asynchronous ``qemu.qmp.QMPClient`` (QEMU's vendored
  ``qemu.qmp`` package, installed in the build venv by configure).  Each
  machine runs it on a private event loop in its own daemon thread,
  started by `start` and joined when the process is reaped.  The join is
  bounded: a thread that does not stop in time is abandoned with a
  warning (it is a daemon), and its pending callers are released with
  an error.  No state is shared between machines.
- The public methods are synchronous and may be called from any thread,
  including from inside a running asyncio event loop: they submit to the
  machine's loop and block the calling thread until the answer.  An
  asyncio caller that must not block its own loop uses
  ``await asyncio.to_thread(machine.command, ...)``.
- QMP events are drained continuously by the machine's loop into the
  machine's `QMPEvents` object, ``machine.events`` (U313 option C,
  U317): a bounded buffer (``max_events``, oldest dropped and counted),
  listeners called on the machine's loop thread, and async iteration
  and ``await events.get()`` for asyncio callers, which wait without
  blocking their loop.  `drain_events`, `wait_event` and
  `events_dropped` stay as the machine's synchronous face of that
  object.  The buffer stays readable after the process has exited.
  Listeners run on the machine's QMP loop thread, so everything that
  waits for that thread (commands, `start`, `stop`, `kill`, blocking
  event waits) raises `MachineError` there instead of hanging.
- ``_QMPClient`` replaces the library's event dispatch, so the
  library's own unbounded default listener never receives an event.

Exit with the coordinator (``exit_with_parent``, the default):

- The child is started with ``-run-with exit-with-parent=on`` (QEMU
  10.2 and later; `start` checks the binary's ``-help`` and raises
  `LaunchError` if it is missing).  QEMU then exits if the coordinator
  dies without stopping it.
- Linux implements it with ``PR_SET_PDEATHSIG`` (SIGTERM), which fires
  when the *thread* that forked the child exits, not the process.  So
  `start` must run on the main thread; it raises `MachineError` on any
  other thread.  FreeBSD (``PROC_PDEATHSIG_CTL``) and macOS (a kqueue
  thread watching the parent PID) track the process, but the same rule
  is applied on every platform.  Only `start` forks: once started, the
  machine may be controlled and stopped from any thread.
- QEMU sets this up while parsing its options and does not re-check its
  parent afterwards, so a coordinator that dies between the exec and
  that point still leaves an orphan.
- On other platforms the option is not passed, and only `stop`, `kill`
  and the context manager clean up.
"""

import asyncio
import collections
import concurrent.futures
import logging
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from types import TracebackType
from typing import (Any, AsyncIterator, Callable, Coroutine, Deque, Dict,
                    List, Mapping, Optional, Sequence, Set, Type, TypeVar)

from qemu.qmp import ExecuteError, QMPClient, QMPError


LOG = logging.getLogger(__name__)

# Platforms where QEMU implements -run-with exit-with-parent=on
# (include/qemu/exit-with-parent.h).
EXIT_WITH_PARENT = sys.platform.startswith(('linux', 'freebsd', 'darwin'))

# Seconds to let the QMP client close its stream once the process is
# reaped (the peer is gone, so this only bounds a library fault), and to
# let the loop's remaining tasks finish being cancelled.
_TEARDOWN_TIMEOUT = 5.0

_T = TypeVar('_T')


class MachineError(Exception):
    """A machine process could not be started, controlled or stopped."""


class ExtensionLoadedError(MachineError):
    """The coordinator has loaded a ``qemu._qemu_<target>`` extension."""


class LaunchError(MachineError):
    """The machine process failed to start or to answer on QMP."""

    def __init__(self, message: str, exitcode: Optional[int],
                 command: str, output: Optional[str]):
        super().__init__(message)
        self.exitcode = exitcode
        self.command = command
        self.output = output


class MachineExited(MachineError):
    """The machine process exited while the coordinator still used it."""

    def __init__(self, message: str, exitcode: Optional[int],
                 output: Optional[str]):
        super().__init__(message)
        self.exitcode = exitcode
        self.output = output


class CommandError(MachineError):
    """The machine answered a QMP command with an error response."""

    def __init__(self, command: str, error: Dict[str, Any]):
        self.command = command
        self.error_class = str(error.get('class', ''))
        self.desc = str(error.get('desc', ''))
        super().__init__(f'{command}: {self.error_class}: {self.desc}')


def loaded_extensions() -> List[str]:
    """Return the ``qemu._qemu_<target>`` modules loaded in this process."""
    return sorted(name for name in sys.modules
                  if name.startswith('qemu._qemu_'))


def supports_exit_with_parent(binary: str, timeout: float) -> bool:
    """True if ``binary -help`` lists ``-run-with exit-with-parent``."""
    proc = subprocess.run([binary, '-help'], stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          timeout=timeout, check=False, text=True,
                          errors='replace')
    return 'exit-with-parent' in proc.stdout


class _Timeout(Exception):
    """A bounded QMP operation did not complete in time."""


class _LoopClosed(Exception):
    """The machine's event loop was shut down under a pending call."""


class _QMPClient(QMPClient):
    """
    QMPClient that hands every event to ``sink`` and keeps no backlog.

    The base class puts each event on its default listener's queue and
    appends it to that listener's history, both unbounded and never read
    here; this override replaces that dispatch.  ``sink`` runs on the
    machine's event loop thread and must not block or raise.

    ``_event_dispatch`` is a private hook of the vendored ``qemu.qmp``
    (0.0.6, ``qemu/qmp/events.py``); if a later version renames it,
    construction fails rather than silently queueing every event.
    """

    def __init__(self, name: str, sink: Callable[[Mapping[str, Any]], None]):
        if not callable(getattr(QMPClient, '_event_dispatch', None)):
            raise MachineError('qemu.qmp.QMPClient has no _event_dispatch;'
                               ' pyqemu.process needs updating for this'
                               ' qemu.qmp version')
        super().__init__(name)
        self._sink = sink

    async def _event_dispatch(self, msg: Any) -> None:
        try:
            self._sink(msg)
        except Exception:  # pylint: disable=broad-except
            # An exception here would tear down the QMP reader.
            LOG.exception('%s: QMP event handler failed', self.name)


class _LoopThread:
    """
    A private asyncio event loop running in its own daemon thread.

    `call` runs a coroutine on it from any other thread and blocks for
    the result.  After `close` starts, `call` raises `_LoopClosed`, and
    calls still pending when `close` returns raise `_LoopClosed` too,
    whether or not their task honoured the cancellation.
    """

    def __init__(self, name: str):
        self.loop = asyncio.new_event_loop()
        self._lock = threading.Lock()
        self._closed = False
        self._pending: Set['concurrent.futures.Future[Any]'] = set()
        self._thread = threading.Thread(target=self.loop.run_forever,
                                        name=f'pyqemu-qmp-{name}',
                                        daemon=True)
        self._thread.start()

    @property
    def thread(self) -> threading.Thread:
        """The thread that runs the loop (and the QMP event listeners)."""
        return self._thread

    def call(self, coro: Coroutine[Any, Any, _T]) -> _T:
        """Run coro on the loop and return its result or raise its error."""
        if threading.current_thread() is self._thread:
            coro.close()
            raise MachineError('a machine cannot be controlled from its own'
                               ' QMP event loop thread')
        with self._lock:
            if self._closed:
                coro.close()
                raise _LoopClosed('QMP event loop closed')
            future = asyncio.run_coroutine_threadsafe(coro, self.loop)
            self._pending.add(future)
        try:
            return future.result()
        except concurrent.futures.CancelledError as exc:
            raise _LoopClosed('QMP event loop closed') from exc
        finally:
            with self._lock:
                self._pending.discard(future)

    def close(self) -> None:
        """
        Cancel what is pending, stop the loop and join its thread.

        Bounded by about twice ``_TEARDOWN_TIMEOUT``.  Idempotent.  If the
        thread does not stop in time it is left behind (it is a daemon)
        and the loop is not closed; the callers are released either way.
        """
        with self._lock:
            if self._closed:
                return
            self._closed = True

        async def cancel_all() -> None:
            this = asyncio.current_task()
            tasks = [t for t in asyncio.all_tasks() if t is not this]
            for task in tasks:
                task.cancel()
            await asyncio.wait_for(
                asyncio.gather(*tasks, return_exceptions=True),
                _TEARDOWN_TIMEOUT)

        try:
            asyncio.run_coroutine_threadsafe(cancel_all(), self.loop).result(
                timeout=_TEARDOWN_TIMEOUT + 1)
        except Exception:  # pylint: disable=broad-except
            LOG.debug('QMP event loop teardown', exc_info=True)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self._thread.join(timeout=_TEARDOWN_TIMEOUT)
        # A caller whose task ignored the cancellation, or never ran
        # because the loop stopped first, must not wait forever.
        with self._lock:
            pending, self._pending = self._pending, set()
        for future in pending:
            future.cancel()
        if self._thread.is_alive():
            LOG.warning('%s: QMP event loop did not stop; abandoned',
                        self._thread.name)
            return
        self.loop.close()


async def _qmp_connect(client: _QMPClient, sock: socket.socket,
                       timeout: Optional[float]) -> None:
    """Accept the QMP greeting on sock within timeout, else `_Timeout`."""
    try:
        await asyncio.wait_for(client.connect(sock), timeout)
    except asyncio.TimeoutError as exc:
        raise _Timeout() from exc


async def _qmp_execute(client: _QMPClient, cmd: str,
                       arguments: Optional[Mapping[str, Any]],
                       timeout: Optional[float]) -> Any:
    """Run one command; its ``return`` value, or `_Timeout`."""
    try:
        return await asyncio.wait_for(client.execute(cmd, arguments), timeout)
    except asyncio.TimeoutError as exc:
        raise _Timeout() from exc


async def _qmp_disconnect(client: _QMPClient) -> None:
    # The peer has exited, so this returns promptly; disconnect()
    # re-raises how the stream ended (e.g. EOFError, or
    # ConnectionResetError after a crash), which is not an error.
    try:
        await asyncio.wait_for(client.disconnect(), _TEARDOWN_TIMEOUT)
    except Exception:  # pylint: disable=broad-except
        LOG.debug('%s: QMP link closed uncleanly after exit', client.name,
                  exc_info=True)


def _close_qmp_link(client: Optional[_QMPClient], loop: _LoopThread) -> None:
    """
    Close a QMP client and its loop thread, once the peer process is
    reaped (or being killed).  Bounded and never raises; shared by
    `MachineProcess` and ``pyqemu.board.SpawnedMachine``.
    """
    if client is not None:
        try:
            loop.call(_qmp_disconnect(client))
        except Exception:  # pylint: disable=broad-except
            LOG.debug('%s: QMP disconnect', client.name, exc_info=True)
    loop.close()


def _refuse_on_loop_thread(thread: Optional[threading.Thread], name: str,
                           what: str) -> None:
    """
    MachineError if called on ``thread``, a machine's QMP loop thread,
    i.e. from one of its QMP event listeners: `start`, `stop`, `kill`
    (and ``SpawnedMachine.close``/``kill``/``qmp``) would wait for that
    very thread, or for a lock held by a caller that waits for it.
    """
    if thread is not None and threading.current_thread() is thread:
        raise MachineError(f'{name}: {what} cannot run on the machine\'s own'
                           ' QMP event loop thread (from a QMP event'
                           ' listener)')


_EventListener = Callable[[Dict[str, Any]], None]


class QMPEvents:
    """
    The QMP events of one machine (U313 option C, U317): a bounded
    buffer, the listeners and the async iterators over it.

    Get it from the machine: `MachineProcess.events` or
    ``pyqemu.board.SpawnedMachine.events``.  It is created with the
    machine and belongs to it alone; it owns no thread and no task.
    Each event is the QMP message as a dict (``event``, ``data``,
    ``timestamp``).

    - Buffer: every event is appended as it arrives; when ``max_events``
      are buffered the oldest is dropped and counted in `dropped`
      (``max_events`` 0 drops, and counts, every event).  `drain`,
      `wait`, `get` and async iteration remove what they return; other
      events stay buffered.  The buffer stays readable after the
      machine has exited.
    - Listeners: `add_listener` registers a callable that receives a
      shallow copy of every new event (or of those named), whether or
      not the buffer keeps it: the nested ``data`` is shared with the
      buffered event and the other listeners, so do not modify it.  It
      runs on the machine's private QMP loop thread, so it must not
      block; an exception it raises is logged and does not stop the
      delivery.  Each event is delivered to the listeners registered
      when it arrived: one removed while that event is being delivered
      may still receive it.  A listener may call `drain`, ``wait``
      without blocking (``timeout`` 0 or less), `add_listener` and
      `remove_listener`.  A blocking `wait` from it raises
      `MachineError`, and so do the machine operations that would wait
      for the QMP thread: ``command``/``hmp``/``start``/``stop``/
      ``kill`` of a `MachineProcess`, ``qmp``/``close``/``kill`` of a
      ``SpawnedMachine``.  To stop the machine on an event, do it from
      another thread (e.g. wake one with the listener).
    - Async: ``async for event in machine.events`` and
      ``async for event in machine.events.watch('STOP', ...)`` yield
      buffered events first, then wait for new ones without blocking the
      caller's event loop; `get` awaits one.  Any number of loops and
      threads may wait at once; each event goes to one consumer.
      Cancelling a wait loses no event.
    - End: `wait` and `get` return None, and iteration stops, whenever
      no matching event is buffered and the machine is not running in
      its start/stop sense (never started, still starting, failed to
      start, stopped, killed, closed); a waiter blocked at that moment
      is released.  A machine process that died without being stopped
      still counts as running until a command or `stop`/`close` reaps
      it, so give a timeout if that can happen.

    Thread-safe: every method may be called from any thread and from
    inside any running asyncio loop.
    """

    def __init__(self, max_events: int = 1024):
        if max_events < 0:
            raise ValueError('max_events must not be negative')
        self._cond = threading.Condition()
        self._buffer: Deque[Dict[str, Any]] = collections.deque(
            maxlen=max_events)
        self._dropped = 0
        self._running = False
        self._listeners: List[Any] = []
        # Async waits: future -> the loop it belongs to
        self._waiters: Dict['asyncio.Future[None]',
                            asyncio.AbstractEventLoop] = {}
        # The thread running the listeners (the machine's QMP loop
        # thread), while it runs them
        self._in_listener: Optional[int] = None

    @property
    def max_events(self) -> int:
        """How many undelivered events the buffer keeps."""
        maxlen = self._buffer.maxlen
        assert maxlen is not None
        return maxlen

    @property
    def dropped(self) -> int:
        """How many events were dropped because the buffer was full."""
        with self._cond:
            return self._dropped

    # Machine side

    def _start(self) -> None:
        """The machine has started: waits block for events."""
        with self._cond:
            self._running = True

    def _stop(self) -> None:
        """The machine is reaped: release every waiter.  Idempotent."""
        with self._cond:
            self._running = False
            self._cond.notify_all()
            waiters = list(self._waiters.items())
        self._wake(waiters)

    def _deliver(self, msg: Mapping[str, Any]) -> None:
        """The QMP sink; on the machine's QMP loop thread, never raises."""
        event = dict(msg)
        with self._cond:
            if len(self._buffer) == self._buffer.maxlen:
                self._dropped += 1
            self._buffer.append(event)
            self._cond.notify_all()
            waiters = list(self._waiters.items())
            listeners = list(self._listeners)
        self._wake(waiters)
        name = event.get('event')
        self._in_listener = threading.get_ident()
        try:
            for listener, names in listeners:
                if names and name not in names:
                    continue
                try:
                    listener(dict(event))
                except Exception:  # pylint: disable=broad-except
                    LOG.exception('QMP event listener %r failed', listener)
        finally:
            self._in_listener = None

    @staticmethod
    def _wake(waiters: List[Any]) -> None:
        for future, loop in waiters:
            try:
                loop.call_soon_threadsafe(QMPEvents._set, future)
            except RuntimeError:
                pass  # that loop is closed; nobody waits there any more

    @staticmethod
    def _set(future: 'asyncio.Future[None]') -> None:
        if not future.done():
            future.set_result(None)

    def _take(self, names: Optional[Set[str]]) -> Optional[Dict[str, Any]]:
        # With self._cond held
        for event in self._buffer:
            if not names or event.get('event') in names:
                self._buffer.remove(event)
                return event
        return None

    # Listeners

    def add_listener(self, listener: _EventListener, *names: str) -> None:
        """
        Call ``listener(event)`` for every new event, or only for the
        events called one of ``names``, on the machine's QMP loop thread
        (see the class).  Registering the same callable again replaces
        its names.  Events buffered before the call are not replayed;
        an event being delivered while it is added may miss it.
        """
        if not callable(listener):
            raise TypeError('listener must be callable')
        with self._cond:
            self._listeners = [entry for entry in self._listeners
                               if entry[0] != listener]
            self._listeners.append((listener, frozenset(names)))

    def remove_listener(self, listener: _EventListener) -> None:
        """
        Stop calling ``listener``; no error if it is not registered.  An
        event already being delivered may still reach it once.
        """
        with self._cond:
            self._listeners = [entry for entry in self._listeners
                               if entry[0] != listener]

    # Synchronous face

    def drain(self) -> List[Dict[str, Any]]:
        """Remove and return every buffered event, oldest first."""
        with self._cond:
            events = list(self._buffer)
            self._buffer.clear()
        return events

    def wait(self, name: Optional[str] = None,
             timeout: Optional[float] = None) -> Optional[Dict[str, Any]]:
        """
        Remove and return the oldest buffered event called ``name`` (any
        event if None), blocking the calling thread up to ``timeout``
        seconds (forever if None) for one to arrive.  None on timeout and
        when the machine is not running (see the class).
        """
        names = None if name is None else {name}
        deadline = None if timeout is None else time.monotonic() + timeout
        with self._cond:
            if (timeout is None or timeout > 0) and \
                    self._in_listener == threading.get_ident():
                raise MachineError('a QMP event listener cannot block'
                                   ' waiting for an event')
            while True:
                event = self._take(names)
                if event is not None or not self._running:
                    return event
                left = None
                if deadline is not None:
                    left = deadline - time.monotonic()
                    if left <= 0:
                        return None
                self._cond.wait(left)

    # Asynchronous face

    async def get(self, name: Optional[str] = None,
                  timeout: Optional[float] = None
                  ) -> Optional[Dict[str, Any]]:
        """`wait` for asyncio: awaits instead of blocking the thread."""
        names = None if name is None else {name}
        try:
            return await asyncio.wait_for(self._next(names), timeout)
        except asyncio.TimeoutError:
            return None

    def watch(self, *names: str) -> AsyncIterator[Dict[str, Any]]:
        """An async iterator over the events called one of ``names``
        (all events without names); it stops as `get` returns None."""
        return _EventIterator(self, set(names))

    def __aiter__(self) -> AsyncIterator[Dict[str, Any]]:
        return _EventIterator(self, set())

    async def _next(self, names: Optional[Set[str]]
                    ) -> Optional[Dict[str, Any]]:
        loop = asyncio.get_running_loop()
        while True:
            with self._cond:
                event = self._take(names)
                if event is not None or not self._running:
                    return event
                future = loop.create_future()
                self._waiters[future] = loop
            try:
                await future
            finally:
                with self._cond:
                    self._waiters.pop(future, None)

    def __repr__(self) -> str:
        with self._cond:
            return (f'<QMPEvents buffered={len(self._buffer)}'
                    f' dropped={self._dropped} running={self._running}>')


class _EventIterator:
    """The async iterator of `QMPEvents.watch`."""

    def __init__(self, events: QMPEvents, names: Set[str]):
        self._events = events
        self._names = names

    def __aiter__(self) -> '_EventIterator':
        return self

    async def __anext__(self) -> Dict[str, Any]:
        # pylint: disable-next=protected-access
        event = await self._events._next(self._names)
        if event is None:
            raise StopAsyncIteration
        return event


class MachineProcess:
    """
    One QEMU machine in its own process, controlled over QMP.

    :param binary: the QEMU system emulator to run.
    :param args: QEMU command-line arguments.  The QMP monitor and
        ``-display none`` are added by the harness.
    :param name: name for logs and the QMP client; not passed to QEMU.
    :param command_timeout: seconds to wait for one QMP response.
    :param launch_timeout: seconds to wait for the QMP greeting.
    :param shutdown_timeout: seconds to wait for a graceful exit before
        the process is killed.
    :param exit_grace: seconds to wait for a process that is exiting to
        be reaped, after its QMP link fails.
    :param exit_with_parent: pass ``-run-with exit-with-parent=on`` where
        QEMU supports it; `start` must then run on the main thread.
    :param max_events: how many undelivered QMP events `events` keeps;
        when the buffer is full the oldest is dropped and counted in
        `events_dropped`.  0 discards (and counts) every event; the
        listeners still receive them.

    Use as a context manager to start the process on entry and stop it
    on exit::

        with MachineProcess(binary, ['-M', 'virt']) as machine:
            machine.command('stop')
            machine.wait_event('STOP', timeout=5)

    ``machine.events`` (`QMPEvents`) also delivers the events to
    listeners and to ``async for``.

    All methods may be called from any thread (`start` only from the
    main thread with ``exit_with_parent``) and from inside a running
    asyncio loop, whose thread they block for the duration of the call,
    except from the machine's own QMP loop thread, where its event
    listeners run: there `start`, `stop`, `kill`, `command`, `hmp` and
    blocking event waits raise `MachineError`.
    """

    # pylint: disable=too-many-instance-attributes

    def __init__(self, binary: str, args: Sequence[str] = (), *,
                 name: Optional[str] = None,
                 command_timeout: Optional[float] = 30.0,
                 launch_timeout: float = 30.0,
                 shutdown_timeout: Optional[int] = 30,
                 exit_grace: float = 1.0,
                 exit_with_parent: bool = True,
                 max_events: int = 1024):
        # pylint: disable=too-many-arguments
        if max_events < 0:
            raise ValueError('max_events must not be negative')
        self.binary = binary
        self.name = name or 'machine'
        self._file_name = re.sub(r'[^A-Za-z0-9_.-]', '_', self.name)[:64]
        self._args = list(args)
        self.exit_with_parent = exit_with_parent and EXIT_WITH_PARENT
        if self.exit_with_parent:
            self._args[:0] = ['-run-with', 'exit-with-parent=on']
        self._command_timeout = command_timeout
        self._launch_timeout = launch_timeout
        self._shutdown_timeout = shutdown_timeout
        self._exit_grace = exit_grace
        # Serializes start, stop and kill; commands do not take it.
        self._lock = threading.Lock()
        self._proc: Optional['subprocess.Popen[bytes]'] = None
        self._client: Optional[_QMPClient] = None
        self._loop: Optional[_LoopThread] = None
        # The QMP loop thread, kept after it stops: start/stop/kill
        # refuse to run on it (a listener), before taking _lock
        self._loop_thread: Optional[threading.Thread] = None
        self._log_path: Optional[str] = None
        self._tmpdir: Optional[str] = None
        self._pid: Optional[int] = None
        self._exitcode: Optional[int] = None
        self._output: Optional[str] = None
        self._stopped = False
        self._events = QMPEvents(max_events)

    # Process state

    @property
    def args(self) -> List[str]:
        """The QEMU arguments, without the harness-managed QMP monitor."""
        return list(self._args)

    @property
    def pid(self) -> Optional[int]:
        """The child's PID once started; kept after it exits."""
        return self._pid

    @property
    def running(self) -> bool:
        """True while the child process is alive."""
        proc = self._proc
        return proc is not None and proc.poll() is None

    @property
    def exitcode(self) -> Optional[int]:
        """The exit status, negative for a signal; None while running."""
        proc = self._proc
        if proc is not None:
            return proc.poll()
        return self._exitcode

    @property
    def output(self) -> Optional[str]:
        """The child's stdout and stderr, available once it is reaped."""
        return self._output

    # Lifecycle

    def _check_start(self) -> None:
        if self._proc is not None or self._stopped:
            raise MachineError(f'{self.name}: already started')
        loaded = loaded_extensions()
        if loaded:
            raise ExtensionLoadedError(
                f'{self.name}: the coordinator has loaded {", ".join(loaded)};'
                ' machines must be started from a process that never'
                ' imports the extension')
        if not self.exit_with_parent:
            return
        if threading.current_thread() is not threading.main_thread():
            raise MachineError(
                f'{self.name}: exit_with_parent needs start() on the main'
                ' thread (Linux ties it to the forking thread); start it'
                ' there or pass exit_with_parent=False')
        try:
            supported = supports_exit_with_parent(self.binary,
                                                  self._launch_timeout)
        except (OSError, subprocess.SubprocessError) as exc:
            self._stopped = True
            raise LaunchError(f'{self.name}: cannot run {self.binary}: {exc}',
                              None, self.binary, None) from exc
        if not supported:
            self._stopped = True
            raise LaunchError(
                f'{self.name}: {self.binary} has no -run-with'
                ' exit-with-parent (QEMU 10.2 or later); pass'
                ' exit_with_parent=False', None, self.binary, None)

    def start(self) -> 'MachineProcess':
        """Start the process and connect QMP; raise `LaunchError` on failure."""
        _refuse_on_loop_thread(self._loop_thread, self.name, 'start')
        with self._lock:
            self._check_start()
            self._launch()
        LOG.debug('%s: started pid %s', self.name, self._pid)
        return self

    def _launch(self) -> None:
        """
        Fork QEMU and connect QMP.  On any failure nothing is left: no
        socket, no temporary directory, no loop thread and no process;
        `pid` stays None and the machine cannot be started again.
        """
        parent_sock, child_sock = socket.socketpair()
        command = [self.binary, '-display', 'none', '-vga', 'none',
                   '-chardev', f'socket,id=mon,fd={child_sock.fileno()}',
                   '-object', 'monitor-qmp,id=qmp,chardev=mon'] + self._args
        command_line = ' '.join(command)
        try:
            self._tmpdir = tempfile.mkdtemp(
                prefix=f'pyqemu-{self._file_name}-')
            self._log_path = os.path.join(self._tmpdir,
                                          f'{self._file_name}.log')
            with open(self._log_path, 'wb') as log_file:
                proc = subprocess.Popen(command, stdin=subprocess.DEVNULL,
                                        stdout=log_file,
                                        stderr=subprocess.STDOUT,
                                        pass_fds=(child_sock.fileno(),))
        except BaseException as exc:
            self._stopped = True
            parent_sock.close()
            self._exitcode = None
            self._output = self._read_log()
            self._remove_tmpdir()
            if not isinstance(exc, OSError):
                raise
            raise LaunchError(f'{self.name}: launch failed: '
                              f'{type(exc).__name__}: {exc}', None,
                              command_line, self._output) from exc
        finally:
            child_sock.close()
        loop: Optional[_LoopThread] = None
        client: Optional[_QMPClient] = None
        try:
            loop = _LoopThread(self._file_name)
            self._loop_thread = loop.thread
            client = loop.call(self._new_client())
            loop.call(self._connect(client, parent_sock))
        except BaseException as exc:
            self._fail_launch(exc, proc, client, loop, parent_sock,
                              command_line)
            raise
        self._proc, self._client, self._loop = proc, client, loop
        self._pid = proc.pid
        self._events._start()  # pylint: disable=protected-access

    async def _new_client(self) -> _QMPClient:
        # pylint: disable-next=protected-access
        return _QMPClient(self._file_name, self._events._deliver)

    async def _connect(self, client: _QMPClient,
                       sock: socket.socket) -> None:
        await _qmp_connect(client, sock, self._launch_timeout)

    def _fail_launch(self, exc: BaseException,
                     proc: 'subprocess.Popen[bytes]',
                     client: Optional[_QMPClient],
                     loop: Optional[_LoopThread],
                     sock: socket.socket, command_line: str) -> None:
        """Reap a launch that failed after the fork; raise LaunchError."""
        self._stopped = True
        killed = False
        try:
            if isinstance(exc, _Timeout) or not isinstance(exc, Exception):
                proc.kill()
            else:
                # The process may be exiting by itself (e.g. an invalid
                # option); give it the grace before killing it.
                try:
                    proc.wait(timeout=self._exit_grace)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    killed = True
            proc.wait()
        finally:
            if loop is not None:
                self._teardown_link(client, loop)
            sock.close()  # no-op if the client took it over
            self._exitcode = proc.returncode
            self._output = self._read_log()
            self._remove_tmpdir()
        if not isinstance(exc, Exception):
            return  # KeyboardInterrupt and the like propagate as they are
        if isinstance(exc, _Timeout):
            reason = (f'no QMP greeting within {self._launch_timeout} s,'
                      ' process killed')
        elif killed:
            reason = (f'failed ({type(exc).__name__}: {exc}), and its'
                      ' cleanup had to kill the process')
        else:
            reason = f'{type(exc).__name__}: {exc}'
        raise LaunchError(f'{self.name}: launch {reason}', self._exitcode,
                          command_line, self._output) from exc

    def stop(self) -> Optional[int]:
        """
        Stop the process and return its exit status.

        If it is still running, ask it to quit over QMP and wait.  If
        that fails and the process is still alive, kill it and raise
        `MachineError`; if it exited on its own meanwhile, return its
        status.  If it had already exited, only reap it.  The process
        is reaped in every case.  Stopping a machine that was never
        started returns None.  `MachineError` from one of its QMP event
        listeners (`QMPEvents`).
        """
        _refuse_on_loop_thread(self._loop_thread, self.name, 'stop')
        with self._lock:
            proc = self._proc
            if proc is None:
                return self._exitcode
            try:
                if proc.poll() is None:
                    self._shutdown(proc)
            finally:
                self._finish(proc)
            return self._exitcode

    def _shutdown(self, proc: 'subprocess.Popen[bytes]') -> None:
        assert self._loop is not None and self._client is not None
        error: Optional[BaseException] = None
        try:
            self._loop.call(self._execute(self._client, 'quit', None))
            proc.wait(timeout=self._shutdown_timeout)
            return
        except (_Timeout, _LoopClosed, QMPError, OSError, EOFError,
                subprocess.TimeoutExpired) as exc:
            error = exc
        # Graceful shutdown failed.  A process that is already exiting
        # (e.g. a guest or HMP quit racing with the quit sent here) gets
        # exit_grace before it is killed.
        try:
            proc.wait(timeout=self._exit_grace)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        if proc.returncode == -signal.SIGKILL:
            raise MachineError(
                f'{self.name}: graceful shutdown failed, process killed'
            ) from error
        # It exited by itself as quit was being sent: an exit, not a
        # failed shutdown.
        LOG.debug('%s: exited with %s while being stopped', self.name,
                  proc.returncode, exc_info=error)

    def kill(self) -> Optional[int]:
        """
        Kill the process with SIGKILL, reap it and return its status.
        `MachineError` from one of its QMP event listeners (`QMPEvents`).
        """
        _refuse_on_loop_thread(self._loop_thread, self.name, 'kill')
        with self._lock:
            proc = self._proc
            if proc is None:
                return self._exitcode
            try:
                if proc.poll() is None:
                    proc.kill()
            finally:
                self._finish(proc)
            return self._exitcode

    def __enter__(self) -> 'MachineProcess':
        if self._proc is None:
            self.start()
        return self

    def __exit__(self, exc_type: Optional[Type[BaseException]],
                 exc_val: Optional[BaseException],
                 exc_tb: Optional[TracebackType]) -> None:
        try:
            self.stop()
        except MachineError:
            if exc_type is None:
                raise
            # Do not mask the exception that is already propagating.
            LOG.warning('%s: error while stopping', self.name, exc_info=True)

    def _finish(self, proc: 'subprocess.Popen[bytes]') -> None:
        """Reap proc (killing it if still alive) and release everything."""
        try:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
        finally:
            client, loop = self._client, self._loop
            self._proc = self._client = self._loop = None
            self._stopped = True
            self._exitcode = proc.returncode
            try:
                if loop is not None:
                    self._teardown_link(client, loop)
            finally:
                try:
                    self._output = self._read_log()
                    self._remove_tmpdir()
                finally:
                    # waiters are released whatever the teardown did
                    self._events._stop()  # pylint: disable=W0212
        LOG.debug('%s: pid %s exited with %s', self.name, self._pid,
                  self._exitcode)

    def _teardown_link(self, client: Optional[_QMPClient],
                       loop: _LoopThread) -> None:
        """Close the QMP client and its loop; the process is reaped."""
        _close_qmp_link(client, loop)

    def _read_log(self) -> Optional[str]:
        if self._log_path is None:
            return None
        try:
            with open(self._log_path, 'rb') as log_file:
                return log_file.read().decode(errors='replace')
        except OSError:
            return None

    def _remove_tmpdir(self) -> None:
        if self._tmpdir is not None:
            shutil.rmtree(self._tmpdir, ignore_errors=True)
            self._tmpdir = None
            self._log_path = None

    # Control link

    def command(self, cmd: str,
                arguments: Optional[Dict[str, Any]] = None) -> Any:
        """
        Run one QMP command and return its ``return`` value.

        Raises `CommandError` for an error response, `MachineExited`
        (after reaping) if the process has exited, and `MachineError`
        if the QMP link failed or timed out while the process is alive.
        """
        proc, client, loop = self._proc, self._client, self._loop
        if proc is None or client is None or loop is None:
            raise MachineError(f'{self.name}: not running')
        try:
            return loop.call(self._execute(client, cmd, arguments))
        except _Timeout as exc:
            # No answer, but the link is up: do not add a grace period.
            if proc.poll() is not None:
                self._raise_exited(exc)
            raise MachineError(
                f'{self.name}: no QMP response to {cmd} within'
                f' {self._command_timeout} s') from exc
        except ExecuteError as exc:
            raise CommandError(cmd, dict(exc.received['error'])) from exc
        except (_LoopClosed, QMPError, EOFError, OSError) as exc:
            # The link broke: the process is most likely exiting.
            if self._wait_exit(proc):
                self._raise_exited(exc)
            raise MachineError(
                f'{self.name}: QMP {cmd} failed: {type(exc).__name__}: {exc}'
            ) from exc

    async def _execute(self, client: _QMPClient, cmd: str,
                       arguments: Optional[Dict[str, Any]]) -> Any:
        return await _qmp_execute(client, cmd, arguments,
                                  self._command_timeout)

    def hmp(self, command_line: str) -> str:
        """Run one HMP command through QMP and return its output."""
        result = self.command('human-monitor-command',
                              {'command-line': command_line})
        return str(result)

    def _raise_exited(self, exc: BaseException) -> None:
        self.stop()
        raise MachineExited(
            f'{self.name}: process exited with {self._exitcode}',
            self._exitcode, self._output) from exc

    def _wait_exit(self, proc: 'subprocess.Popen[bytes]') -> bool:
        deadline = time.monotonic() + self._exit_grace
        while proc.poll() is None:
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.02)
        return True

    # QMP events

    @property
    def events(self) -> QMPEvents:
        """
        This machine's QMP events: listeners, async iteration and the
        bounded buffer (`QMPEvents`).  The same object for the machine's
        whole life, readable before `start` and after `stop`.
        """
        return self._events

    @property
    def events_dropped(self) -> int:
        """How many QMP events were dropped because the buffer was full
        (``events.dropped``)."""
        return self._events.dropped

    def drain_events(self) -> List[Dict[str, Any]]:
        """
        Remove and return every buffered QMP event, oldest first
        (``events.drain()``).

        Does not block.  Each event is the QMP message as a dict
        (``event``, ``data``, ``timestamp``).
        """
        return self._events.drain()

    def wait_event(self, name: Optional[str] = None,
                   timeout: Optional[float] = None
                   ) -> Optional[Dict[str, Any]]:
        """
        Remove and return the oldest buffered event called ``name`` (any
        event if None), waiting up to ``timeout`` seconds (forever if
        None) for one to arrive.  Other events stay buffered
        (``events.wait(name, timeout)``).

        Returns None on timeout, and at once (even with ``timeout=None``)
        whenever no such event is buffered and the machine is not
        running in the `start`/`stop` sense: never started, still inside
        `start`, failed to start, or stopped/killed.  A process that died
        without being stopped is still "running" here until a command or
        `stop` reaps it, so give a timeout if that can happen.
        """
        return self._events.wait(name, timeout)
