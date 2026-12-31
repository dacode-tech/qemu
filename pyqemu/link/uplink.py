# SPDX-License-Identifier: GPL-2.0-or-later
"""
The host-network uplink of an Ethernet segment (U328, D47; the
QEMU-way adapter of pyqemu-vswitch.md section 2.6).

An uplink is one more port of a `pyqemu.link.coordinator.EthSegment`
whose far side is the host network.  The adapter does not touch the
host network itself: it starts a guest-less QEMU child that owns the
host backend and joins it, through a QEMU hub, to a ``stream`` netdev
whose other end is this adapter::

    qemu-system-* -M none -nodefaults -display none
        -run-with exit-with-parent=on
        -chardev socket,id=qmp,fd=<Q> -object monitor-qmp,...,chardev=qmp
        -netdev <backend>,id=uplink
        -netdev stream,id=switch,server=off,addr.type=fd,addr.str=<D>
        -netdev hubport,id=h0,hubid=0,netdev=uplink
        -netdev hubport,id=h1,hubid=0,netdev=switch

``<D>`` and ``<Q>`` are the child ends of two socketpairs passed to the
child (no filesystem name).  The data socket carries QEMU's ``stream``
framing: a 32-bit big-endian length, then one Ethernet frame
(``net/stream_data.c``).  The QMP socket is used once, to know the
child finished initialising (its netdevs exist) before the uplink is
reported up; a child that exits first (a refused backend, missing
privilege) makes `start` raise `OSError` with the tail of its stderr.

Backends (D47): the uplink is off by default and the backend is always
named by the caller.  ``tap`` and ``bridge`` are the Linux backends
(the primary target), ``vmnet-host``, ``vmnet-shared`` and
``vmnet-bridged`` the macOS ones; ``user`` (slirp) only with
``slirp=True``, an explicit request.  Any other netdev type is refused,
so the uplink never becomes a back door for a socket backend.  The
backend's options are QEMU's (``-netdev`` syntax, ``,,`` for a literal
comma); ``id`` is set by the adapter.  QEMU itself refuses a backend
this host or build lacks.

Privilege and security boundary (``docs/system/security.rst``): the
switch and this adapter need no privilege.  The host exposure is
exactly that of the chosen backend in the child, and so is the
privilege it needs: ``tap`` an fd passed by a privileged parent
(``pass_fds`` plus ``fd=N``) or a persistent tap the user may open,
``bridge`` the setuid ``qemu-bridge-helper`` and its ACL, vmnet root or
an entitlement; ``user`` none.  The child runs with the caller's
credentials and ``-run-with exit-with-parent=on``.  On Linux that is
``PR_SET_PDEATHSIG``, which follows the thread that forked, so the
uplink forks from its own owner thread, which lives until the child
exits: the child dies with this process, never with the thread that
called `start`.  Hardening such as ``-sandbox`` or
``-run-with user=`` goes in ``extra_args``.  Frames from the host are
untrusted input: each is bounded (``max_frame``) and then goes through
the segment's forwarding core like any port's (invalid, rate and table
bounds).

Time: frames from the host are host-time traffic.  The segment stamps
them on arrival (the master time of the last barrier under lockstep,
as for a peer that is not a participant), so a run with an uplink is
not repeatable; the segment reports it (``repeatable``).

All state is per instance; nothing is module-global.
"""

import collections
import json
import logging
import os
import queue
import select
import socket
import struct
import subprocess
import threading
import time
from typing import (Any, Callable, Deque, Dict, List, Optional, Sequence,
                    Tuple)

from . import switch

LOG = logging.getLogger(__name__)

# The netdev types an uplink may use (D47): Linux tap/bridge, macOS vmnet.
HOST_BACKENDS = ('tap', 'bridge', 'vmnet-host', 'vmnet-shared',
                 'vmnet-bridged')
# slirp: only on an explicit request (``slirp=True``).
SLIRP_BACKEND = 'user'

DEFAULT_QUEUE_FRAMES = 1024
# QEMU's NET_BUFSIZE (include/net/net.h): the child's stream netdev
# closes the connection on a longer frame (net_fill_rstate)
NET_BUFSIZE = 4096 + 65536
DEFAULT_START_TIMEOUT_S = 10.0
_LEN = struct.Struct('>I')          # net/stream_data.c framing
_STDERR_TAIL = 4096

Launcher = Callable[[List[str], Tuple[int, ...]], Any]


def netdev_type(netdev: str) -> str:
    """The netdev type of a ``-netdev`` option string: its first
    option, with or without ``type=`` (not validated: `check_netdev`
    does that)."""
    kind = split_options(netdev)[0]
    return kind[len('type='):] if kind.startswith('type=') else kind


def split_options(netdev: str) -> List[str]:
    """Split a QEMU option string at single commas (``,,`` is a literal
    comma, as QEMU's option parser reads it)."""
    parts = ['']
    i = 0
    while i < len(netdev):
        char = netdev[i]
        if char == ',':
            if netdev[i + 1:i + 2] == ',':
                parts[-1] += ','
                i += 2
                continue
            parts.append('')
        else:
            parts[-1] += char
        i += 1
    return parts


def check_netdev(netdev: Any, slirp: bool = False) -> str:
    """
    Validate an uplink backend; return its type.

    Only QEMU's key=value form is accepted: the JSON form (``{...}``) is
    refused, and so is a ``type`` or ``id`` key after the first option
    (QEMU's option parser keeps the last ``type``, so ``tap,type=socket``
    would make a socket netdev), also as a boolean (``type``,
    ``notype``).

    :raise ValueError: not a string, empty, the JSON form, a type that is
        not an uplink backend, ``user`` without ``slirp=True``, or a
        later ``type`` or an ``id`` option.
    """
    if not isinstance(netdev, str) or not netdev or '\0' in netdev:
        raise ValueError(f'uplink netdev {netdev!r}')
    if netdev.lstrip().startswith('{'):
        raise ValueError('the JSON netdev form is not accepted for an '
                         'uplink')
    parts = split_options(netdev)
    kind = netdev_type(netdev)
    if kind == SLIRP_BACKEND:
        if not slirp:
            raise ValueError('the user (slirp) uplink needs slirp=True')
    elif kind not in HOST_BACKENDS:
        raise ValueError(f'uplink netdev type {kind!r}: one of '
                         f'{", ".join(HOST_BACKENDS)}, or '
                         f'{SLIRP_BACKEND} with slirp=True')
    for part in parts[1:]:
        key = part.split('=', 1)[0]
        if key in ('id', 'noid'):
            raise ValueError('the uplink netdev id is set by the adapter')
        if key in ('type', 'notype'):
            raise ValueError('the uplink netdev type is its first option '
                             'only')
    return kind


def _default_launcher(argv: List[str], pass_fds: Tuple[int, ...]) -> Any:
    # pylint: disable-next=consider-using-with
    return subprocess.Popen(argv, pass_fds=pass_fds,
                            stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE)


class EthUplink:
    """
    A host-network uplink (module docstring).  Made and owned by
    `EthSegment.attach_uplink`, which starts it; `close` (also called by
    the segment's and the coordinator's teardown) stops the child.

    :param netdev: the backend, a ``-netdev`` option string without
        ``id`` (``tap,ifname=tap0,script=no,downscript=no``,
        ``bridge,br=br0``, ``vmnet-shared``, ``user`` ...).
    :param binary: the ``qemu-system-*`` binary of the child (any
        target: the child has no guest).
    :param slirp: allow the ``user`` (slirp) backend.
    :param pass_fds: descriptors the child inherits, e.g. a tap fd a
        privileged parent opened (``tap,fd=N``).
    :param extra_args: more child arguments (``-sandbox on``,
        ``-run-with user=...``), passed as is: trusted caller input,
        not checked like ``netdev`` (they could add any netdev).
    :param max_frame: the longest frame taken from or sent to the
        child, at most QEMU's ``NET_BUFSIZE`` (69632, the default); a
        longer length from the child closes the uplink (QEMU never
        sends one), a longer frame toward it is dropped and counted
        (``tx_dropped``; the child would close the stream on one over
        ``NET_BUFSIZE``).
    :param max_queue_frames: frames queued toward the child at most;
        more are dropped and counted (a send never blocks).
    :param start_timeout_s: how long `start` waits for the child.
    :param launcher: ``launcher(argv, pass_fds)`` returning a process
        (``poll``, ``wait``, ``kill``, ``terminate``, ``pid``,
        ``stderr``); default `subprocess.Popen` (tests pass a fake).
    :param deliver: ``deliver(frame)`` for each frame from the host, on
        the reader thread.
    :param on_closed: called once, no lock held, when an uplink that was
        up closes: its child or stream went away, or `close`.
    """

    # pylint: disable=too-many-instance-attributes

    def __init__(self, netdev: str, *, binary: str, slirp: bool = False,
                 pass_fds: Sequence[int] = (),
                 extra_args: Sequence[str] = (),
                 max_frame: int = switch.DEFAULT_MAX_FRAME,
                 max_queue_frames: int = DEFAULT_QUEUE_FRAMES,
                 start_timeout_s: float = DEFAULT_START_TIMEOUT_S,
                 launcher: Optional[Launcher] = None,
                 deliver: Optional[Callable[[bytes], None]] = None,
                 on_closed: Optional[Callable[[], None]] = None,
                 name: Optional[str] = None):
        # pylint: disable=too-many-arguments,too-many-locals
        self.kind = check_netdev(netdev, slirp)
        if not isinstance(binary, str) or not binary:
            raise ValueError(f'uplink binary {binary!r}')
        fds = tuple(pass_fds)
        if any(isinstance(fd, bool) or not isinstance(fd, int) or fd < 0
               for fd in fds):
            raise ValueError(f'pass_fds {pass_fds!r}')
        args = list(extra_args)
        if any(not isinstance(a, str) for a in args):
            raise ValueError(f'extra_args {extra_args!r}')
        for key, value in (('max_frame', max_frame),
                           ('max_queue_frames', max_queue_frames)):
            if isinstance(value, bool) or not isinstance(value, int) or \
               value < 1:
                raise ValueError(f'{key} {value!r}')
        if max_frame > NET_BUFSIZE:
            raise ValueError(f'max_frame {max_frame} over QEMU\'s '
                             f'NET_BUFSIZE {NET_BUFSIZE}')
        if isinstance(start_timeout_s, bool) or \
           not isinstance(start_timeout_s, (int, float)) or \
           start_timeout_s <= 0:
            raise ValueError(f'start_timeout_s {start_timeout_s!r}')
        self.netdev = netdev
        self.binary = binary
        self.name = name or f'uplink:{self.kind}'
        self.pass_fds = fds
        self.extra_args = args
        self.max_frame = max_frame
        self.start_timeout_s = float(start_timeout_s)
        self._launcher = launcher or _default_launcher
        self._deliver = deliver or (lambda frame: None)
        self._on_closed = on_closed
        # _lock guards state, reason, the counters, _proc and _sock;
        # never held across deliver, on_closed or a blocking call
        self._lock = threading.Lock()
        self.state = 'new'          # new, starting, up, closed
        self._owner: Optional[threading.Thread] = None
        # serialises _teardown: close() and a worker's _lost may race
        self._teardown_lock = threading.Lock()
        self.reason: Optional[str] = None
        self._proc: Any = None
        self._sock: Optional[socket.socket] = None
        self._queue: 'queue.Queue[Optional[bytes]]' = queue.Queue(
            max_queue_frames)
        self._stop = threading.Event()
        self._threads: List[threading.Thread] = []
        self._stderr: Deque[bytes] = collections.deque()
        self._stderr_len = 0
        self.counters: Dict[str, int] = {
            'rx': 0, 'rx_bytes': 0, 'tx': 0, 'tx_bytes': 0,
            'tx_dropped': 0, 'tx_down': 0}

    def __repr__(self) -> str:
        return f'<EthUplink {self.kind} {self.state}>'

    # -- child ------------------------------------------------------------

    def argv(self, data_fd: int, qmp_fd: int) -> List[str]:
        """The child's command line for the given child descriptors."""
        return [self.binary, '-M', 'none', '-nodefaults',
                '-display', 'none', '-run-with', 'exit-with-parent=on',
                '-chardev', f'socket,id=qmp,fd={qmp_fd}',
                '-object', 'monitor-qmp,id=qmp,chardev=qmp',
                '-netdev', f'{self.netdev},id=uplink',
                '-netdev', 'stream,id=switch,server=off,addr.type=fd,'
                f'addr.str={data_fd}',
                '-netdev', 'hubport,id=h0,hubid=0,netdev=uplink',
                '-netdev', 'hubport,id=h1,hubid=0,netdev=switch',
                ] + self.extra_args

    def start(self) -> 'EthUplink':
        """
        Start the child and wait until it is initialised (its QMP
        answers); then start the reader and writer.  Once only.

        :raise OSError: the child could not be started, exited or did
            not answer within ``start_timeout_s`` (the message has its
            stderr tail); nothing is left running.
        """
        with self._lock:
            if self.state != 'new':
                raise RuntimeError(f'{self.name}: already started')
            self.state = 'starting'
        data, data_child = socket.socketpair()
        qmp, qmp_child = socket.socketpair()
        try:
            argv = self.argv(data_child.fileno(), qmp_child.fileno())
            proc = self._launch(argv, (data_child.fileno(),
                                       qmp_child.fileno()) + self.pass_fds,
                                (data_child, qmp_child))
            self._spawn(self._drain_stderr, 'stderr')
            self._handshake(qmp)
            with self._lock:
                if self.state != 'starting':
                    raise OSError('closed while starting')
                self._sock = data
                self.state = 'up'
        except BaseException as exc:
            data.close()
            qmp.close()
            self._kill()
            with self._lock:
                self.state = 'closed'
                self.reason = f'start failed: {exc}'
            self._join()
            if isinstance(exc, OSError):
                text = f'{self.name}: {exc.strerror or exc}' \
                    f'{self._tail_text()}'
                if exc.errno:
                    raise OSError(exc.errno, text) from exc
                raise OSError(text) from exc
            raise
        qmp.close()
        self._spawn(self._reader, 'reader')
        self._spawn(self._writer, 'writer')
        LOG.info('%s: up (pid %s); a run with an uplink is not '
                 'repeatable', self.name, getattr(proc, 'pid', None))
        return self

    def _launch(self, argv: List[str], pass_fds: Tuple[int, ...],
                child_ends: Tuple[socket.socket, ...]) -> Any:
        """
        Start the child from the uplink's own owner thread and return
        the process.  ``-run-with exit-with-parent=on`` is
        ``PR_SET_PDEATHSIG`` on Linux, which follows the *thread* that
        forked: the owner thread forks the child and then waits for it,
        so it lives exactly as long as the child, whichever thread
        called `start` (a short-lived worker included).
        """
        result: Dict[str, Any] = {}
        launched = threading.Event()

        def own() -> None:
            try:
                result['proc'] = self._launcher(argv, pass_fds)
            except BaseException as exc:  # pylint: disable=broad-except
                result['error'] = exc
            finally:
                for sock in child_ends:
                    sock.close()
                launched.set()
            proc = result.get('proc')
            if proc is None:
                return
            try:
                proc.wait()      # reaps the child; ends with it
            except Exception:  # pylint: disable=broad-except
                LOG.exception('%s: waiting for the child failed',
                              self.name)

        self._owner = threading.Thread(target=own, daemon=True,
                                       name=f'{self.name} owner')
        self._owner.start()
        with self._lock:
            self._threads.append(self._owner)
        launched.wait()
        if 'error' in result:
            raise result['error']
        proc = result['proc']
        with self._lock:
            self._proc = proc
            stopped = self._stop.is_set()
        if stopped:
            raise OSError('closed while starting')
        return proc

    def _spawn(self, target: Callable[[], None], what: str) -> None:
        thread = threading.Thread(target=target, daemon=True,
                                  name=f'{self.name} {what}')
        # started before it is listed: close() may join concurrently
        thread.start()
        with self._lock:
            self._threads.append(thread)

    def _handshake(self, qmp: socket.socket) -> None:
        """Wait for the greeting and the answer to qmp_capabilities: the
        child's command line, netdevs included, is processed by then."""
        end = time.monotonic() + self.start_timeout_s
        buf = b''
        sent = False
        while True:
            while b'\n' in buf:
                line, buf = buf.split(b'\n', 1)
                try:
                    msg = json.loads(line)
                except ValueError as exc:
                    raise OSError('child QMP: malformed reply') from exc
                if 'QMP' in msg and not sent:
                    qmp.sendall(b'{"execute": "qmp_capabilities"}\n')
                    sent = True
                elif 'return' in msg:
                    return
                elif 'error' in msg:
                    raise OSError(f'child QMP: {msg["error"]}')
            left = end - time.monotonic()
            if left <= 0:
                raise OSError('child did not initialise within '
                              f'{self.start_timeout_s} s')
            qmp.settimeout(min(left, 0.1))
            try:
                chunk = qmp.recv(4096)
            except socket.timeout:
                chunk = None
            if chunk == b'':
                code = self._wait_exit(1.0)
                raise OSError(f'child exited during start (code {code})')
            if chunk:
                buf += chunk
                if len(buf) > 65536:
                    raise OSError('child QMP: reply too long')

    def _wait_exit(self, timeout: float) -> Optional[int]:
        proc = self._proc
        if proc is None:
            return None
        try:
            return proc.wait(timeout)
        except subprocess.TimeoutExpired:
            return None

    def _kill(self) -> None:
        """Stop the child: terminate, then kill (no lock held)."""
        with self._lock:
            proc = self._proc
        try:
            if proc is None or proc.poll() is not None:
                return
            try:
                proc.terminate()
                proc.wait(2)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(5)
        except subprocess.TimeoutExpired:
            LOG.warning('%s: child pid %s did not exit after SIGKILL',
                        self.name, getattr(proc, 'pid', None))
        except Exception as exc:  # pylint: disable=broad-except
            # ProcessLookupError and the like: never raised by close
            LOG.warning('%s: stopping the child failed: %s', self.name,
                        exc)

    def _drain_stderr(self) -> None:
        """Keep the last bytes of the child's stderr (its thread)."""
        stream = getattr(self._proc, 'stderr', None)
        if stream is None:
            return
        try:
            while True:
                chunk = stream.read1(4096) if hasattr(stream, 'read1') \
                    else stream.read(4096)
                if not chunk:
                    return
                with self._lock:
                    self._stderr.append(chunk)
                    self._stderr_len += len(chunk)
                    while self._stderr_len - len(self._stderr[0]) >= \
                            _STDERR_TAIL:
                        self._stderr_len -= len(self._stderr.popleft())
        except (OSError, ValueError):
            return
        finally:
            try:
                stream.close()
            except OSError:
                pass

    def stderr_tail(self) -> str:
        """The last bytes (about 4 KiB) the child wrote to stderr."""
        with self._lock:
            data = b''.join(self._stderr)
        return data[-_STDERR_TAIL:].decode('utf-8', 'replace')

    def _tail_text(self) -> str:
        # give the drain thread a moment to read what an exiting child
        # wrote
        with self._lock:
            threads = list(self._threads)
        for thread in threads:
            if thread.name.endswith('stderr') and \
               thread is not threading.current_thread():
                thread.join(1)
        tail = self.stderr_tail().strip()
        return f'; child stderr: {tail}' if tail else ''

    # -- traffic ----------------------------------------------------------

    def send(self, frame: bytes) -> bool:
        """Queue one frame toward the host, never blocking; False (and
        counted) if it was dropped (not up: ``tx_down``; empty, over
        ``max_frame`` or the queue full: ``tx_dropped``)."""
        with self._lock:
            if self.state != 'up':
                self.counters['tx_down'] += 1
                return False
            if not frame or len(frame) > self.max_frame:
                self.counters['tx_dropped'] += 1
                return False
        try:
            self._queue.put_nowait(bytes(frame))
        except queue.Full:
            with self._lock:
                self.counters['tx_dropped'] += 1
            return False
        return True

    def _writer(self) -> None:
        while True:
            frame = self._queue.get()
            if frame is None or self._stop.is_set():
                return
            with self._lock:
                sock = self._sock
            if sock is None:
                return
            try:
                sock.sendall(_LEN.pack(len(frame)) + frame)
            except OSError as exc:
                self._lost(f'stream write failed: {exc}')
                return
            with self._lock:
                self.counters['tx'] += 1
                self.counters['tx_bytes'] += len(frame)

    def _recv_exact(self, sock: socket.socket, size: int) -> Optional[bytes]:
        buf = b''
        while len(buf) < size:
            # poll, so the socket stays blocking for the writer
            ready, _, _ = select.select([sock], [], [], 0.2)
            if self._stop.is_set():
                return None
            if not ready:
                continue
            chunk = sock.recv(size - len(buf))
            if not chunk:
                return None
            buf += chunk
        return buf

    def _reader(self) -> None:
        with self._lock:
            sock = self._sock
        if sock is None:
            return
        try:
            while not self._stop.is_set():
                head = self._recv_exact(sock, _LEN.size)
                if head is None:
                    break
                (size,) = _LEN.unpack(head)
                if size == 0 or size > self.max_frame:
                    self._lost(f'stream frame length {size} outside '
                               f'1..{self.max_frame}')
                    return
                frame = self._recv_exact(sock, size)
                if frame is None:
                    break
                with self._lock:
                    self.counters['rx'] += 1
                    self.counters['rx_bytes'] += size
                try:
                    self._deliver(frame)
                except Exception:  # pylint: disable=broad-except
                    LOG.exception('%s: deliver failed', self.name)
        except (OSError, ValueError) as exc:
            # ValueError: the socket was closed under select
            self._lost(f'stream read failed: {exc}')
            return
        if not self._stop.is_set():
            code = self._wait_exit(1.0)
            self._lost(f'child closed the stream (exit code {code})')

    def _lost(self, reason: str) -> None:
        """The child or its stream went away (a worker thread): closed
        for good; ``on_closed`` once."""
        with self._lock:
            if self.state != 'up' or self._stop.is_set():
                return
            self.state = 'closed'
            self.reason = reason
        self._stop.set()
        # tear the child down before waiting for its stderr tail: a
        # child that still holds stderr open must not delay its kill
        self._teardown()
        LOG.warning('%s: closed: %s%s', self.name, reason, self._tail_text())
        self._notify_closed()

    def _notify_closed(self) -> None:
        """Call ``on_closed`` once (no lock held)."""
        with self._lock:
            due, self._on_closed = self._on_closed, None
        if due is not None:
            try:
                due()
            except Exception:  # pylint: disable=broad-except
                LOG.exception('%s: on_closed failed', self.name)

    def _teardown(self) -> None:
        """Stop the child and close the stream (no lock held; never
        raises; serialised, so close() and a worker's _lost do not
        interleave)."""
        with self._teardown_lock:
            self._teardown_locked()

    def _teardown_locked(self) -> None:
        self._kill()
        with self._lock:
            sock, self._sock = self._sock, None
        if sock is not None:
            try:
                # wakes a writer blocked in sendall
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass

    def _join(self) -> None:
        with self._lock:
            threads = list(self._threads)
        for thread in threads:
            if thread is not threading.current_thread():
                thread.join(5)

    def close(self) -> None:
        """Stop the child and the threads (state ``closed``).
        Idempotent and never raises; ``on_closed`` is called once if the
        uplink was up (so its segment port goes down)."""
        with self._lock:
            was_up = self.state == 'up'
            if self.state != 'closed':
                self.state = 'closed'
                self.reason = self.reason or 'closed'
        self._stop.set()
        self._teardown()
        self._join()
        if was_up:
            self._notify_closed()

    # -- report -----------------------------------------------------------

    def status(self) -> Dict[str, Any]:
        """``kind`` (the netdev type), ``netdev``, ``state`` (``new``,
        ``starting``, ``up``, ``closed``), ``reason`` (why it closed), ``pid``,
        ``returncode`` and the ``counters`` (``rx``, ``rx_bytes``,
        ``tx``, ``tx_bytes``, ``tx_dropped``: empty, over ``max_frame``
        or queue full, ``tx_down``: not up)."""
        with self._lock:
            proc = self._proc
            out = {'kind': self.kind, 'netdev': self.netdev,
                   'state': self.state, 'reason': self.reason,
                   'counters': dict(self.counters)}
        out['pid'] = getattr(proc, 'pid', None)
        out['returncode'] = proc.poll() if proc is not None else None
        return out
