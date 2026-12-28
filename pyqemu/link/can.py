# SPDX-License-Identifier: GPL-2.0-or-later
"""
CAN on the pyqemu link: the PORT_CAN frame payload and the coordinator's
Linux SocketCAN bridge (D77 O2 stage B, O3, O9).

Frame payload (D77 O3).  One CAN frame is the payload of one
STREAM_DATA message on a PORT_CAN port: a fixed 72-byte little-endian
frame with the layout of QEMU's ``qemu_can_frame`` and SocketCAN's
``canfd_frame``::

    offset size field
    0      4    can_id: bits 0-28 identifier, 29 ERR, 30 RTR, 31 EFF
    4      1    length: data bytes, 0..8 classical, 0..64 CAN FD
    5      1    flags: 0x01 BRS, 0x02 ESI, 0x10 TYPE_FD
    6      2    reserved: sent as zero, ignored on receipt
    8      64   data, zero past ``length``

The wire layout is little-endian whatever the host; the SocketCAN
structures (``can_frame``, ``canfd_frame``) are in host byte order and
are converted at the bridge (`to_kernel`, `from_kernel`).

A sender normalises an RTR or error frame (``can_id`` bit 30 or 29) to
length 0 with no data, as O3 states; a receiver does not check that
(lenient).  A CAN FD length need not be a DLC size (0-8, 12, 16, 20,
24, 32, 48, 64): O3 carries any 0..64 as is, and a host interface may
refuse or pad a length that is not one.

A receiver refuses (D6 ``ERR_MALFORMED``; an event, so dropped and
counted) a payload that is not 72 bytes, has a flag bit outside BRS,
ESI and TYPE_FD, or a length over 8 without TYPE_FD or over 64 with it.
CAN XL is not carried.  The C side is ``net/can/can_pyqemu_link_frame.c``
(``can-host-pyqemu-link``); both are checked against the same golden
bytes.

SocketCAN bridge.  `SocketCanBridge` joins a Linux SocketCAN interface
(default ``vcan0``) to a `pyqemu.link.coordinator.CanSegment` with the
standard library only (``socket.AF_CAN``, ``CAN_RAW``,
``CAN_RAW_FD_FRAMES``; no new dependency).  It lives in the coordinator
process (P2 placement), never in a QEMU child, and is made by
`CanSegment.attach_socketcan`:

- classical frames (16-byte ``can_frame``) and, once the socket has
  ``CAN_RAW_FD_FRAMES``, FD frames (72-byte ``canfd_frame``) both ways;
  FD is tried when the interface MTU allows it and ``ensure_fd`` makes a
  failure an error (else FD frames toward the host are dropped and
  counted);
- CAN XL is never enabled: ``ensure_xl=True`` is refused, and a read of
  any other size is dropped and counted;
- error frames are dropped by default (``error_frames=False`` leaves
  the kernel error filter at 0, and any error frame read is dropped);
  ``recv_own_msgs`` stays off, so the bridge never reads back what it
  wrote;
- the interface going down: Linux binds a ``CAN_RAW`` socket to a down
  interface and reports ``ENETDOWN`` on the socket instead (once on a
  read, on every write).  The bridge keeps its socket and enters state
  ``down`` (logged once per episode, frames toward the host dropped
  and counted); every ``retry_s`` it reads the interface flags
  (``SIOCGIFFLAGS``, ``link_probe``) and goes back ``up`` (logged once)
  when ``IFF_UP`` is set again, or at once when a frame arrives or a
  trial write succeeds (writes are tried while down only when the flags
  cannot be read).  There is no close and reopen, so no flapping;
- the interface going away (``ENODEV`` on a read, ``ENXIO`` or
  ``ENODEV`` on a write; the socket is unbound) closes the bridge for
  good (state ``closed``) and calls ``on_closed`` (the segment then
  drops it, so the name can be attached again);
- frames from the host are forwarded whatever the guests' run state
  (D77 O9: also while a VM is paused) and stamped with the
  coordinator's clock (``vtime_ns``; master time under lockstep);
- writes never block: the socket is non-blocking, and a write the
  kernel does not take (``EAGAIN``, ``ENOBUFS``) is dropped and counted;
- reads run on the bridge's own reader thread in the coordinator
  process, which waits with a timeout so `close` returns promptly.

`socketcan_available` probes for the facility; `check_supported` raises
at validation time on a host without it (not Linux, or no ``AF_CAN``).
``socket_factory``, ``mtu_probe`` and ``link_probe`` make the bridge
testable with a fake socket.  All state is per instance; nothing is
module-global.

Behaviour reference only (D62/G14): Renode's ``SocketCANBridge.cs`` and
``CANHub.cs`` (MIT) were read for behaviour; no code is copied.
"""

import errno
import logging
import select
import socket
import struct
import sys
import threading
import time
from typing import Any, Callable, Dict, NamedTuple, Optional


LOG = logging.getLogger(__name__)

FRAME_SIZE = 72
CLASSIC_MAX = 8
FD_MAX = 64

EFF_FLAG = 0x80000000
RTR_FLAG = 0x40000000
ERR_FLAG = 0x20000000
SFF_MASK = 0x000007ff
EFF_MASK = 0x1fffffff

FLAG_BRS = 0x01
FLAG_ESI = 0x02
FLAG_TYPE_FD = 0x10
FLAGS = FLAG_BRS | FLAG_ESI | FLAG_TYPE_FD

_FRAME = struct.Struct('<IBB2x64s')

# Linux SocketCAN (linux/can.h)
CAN_MTU = 16
CANFD_MTU = 72
# host byte order: linux/can.h can_frame and canfd_frame
_KERNEL_CLASSIC = struct.Struct('=IB3x8s')
_KERNEL_FD = struct.Struct('=IBB2x64s')
_CANFD_BRS = 0x01
_CANFD_ESI = 0x02
_CANFD_FDF = 0x04
_SIOCGIFFLAGS = 0x8913
_SIOCGIFMTU = 0x8921
_IFF_UP = 0x1
_IFNAMSIZ = 16
_SOL_CAN_RAW = 101          # socket.SOL_CAN_RAW where it exists
_CAN_RAW_ERR_FILTER = 2
_CAN_RAW_RECV_OWN_MSGS = 4
_CAN_RAW_FD_FRAMES = 5

DEFAULT_IFNAME = 'vcan0'
DEFAULT_RETRY_S = 1.0
_POLL_S = 0.2               # reader wake-up for close and the probe
_READ_BURST = 256           # frames read per wake-up at most


class CanFrameError(ValueError):
    """A CAN frame or payload breaks the D77 O3 rules (``ERR_MALFORMED``
    on the wire)."""


class CanFrame(NamedTuple):
    """
    One CAN frame.  ``data`` holds exactly ``length`` bytes (empty for
    RTR and error frames); ``flags`` are the O3 flags (TYPE_FD marks a
    CAN FD frame).
    """
    can_id: int
    data: bytes = b''
    flags: int = 0

    @property
    def fd(self) -> bool:
        """A CAN FD frame."""
        return bool(self.flags & FLAG_TYPE_FD)

    @property
    def extended(self) -> bool:
        """A 29-bit identifier (EFF)."""
        return bool(self.can_id & EFF_FLAG)

    @property
    def error(self) -> bool:
        """An error frame (ERR)."""
        return bool(self.can_id & ERR_FLAG)

    @property
    def ident(self) -> int:
        """The identifier: 29 bits with EFF, else 11 bits."""
        return self.can_id & (EFF_MASK if self.extended else SFF_MASK)


def _rule(length: int, flags: int) -> Optional[str]:
    if flags & ~FLAGS & 0xff:
        return f'unknown flag bits {flags & ~FLAGS:#04x}'
    if flags & FLAG_TYPE_FD:
        if length > FD_MAX:
            return f'CAN FD length {length} over {FD_MAX}'
    elif length > CLASSIC_MAX:
        return f'classical CAN length {length} over {CLASSIC_MAX}'
    return None


def check(payload: bytes) -> Optional[str]:
    """None if ``payload`` is a valid O3 frame, else the rule it breaks."""
    if len(payload) != FRAME_SIZE:
        return f'CAN frame payload of {len(payload)} bytes, not {FRAME_SIZE}'
    return _rule(payload[4], payload[5])


def encode(frame: CanFrame) -> bytes:
    """
    The 72-byte payload of ``frame``.

    :raise CanFrameError: the frame breaks a rule (or ``can_id`` is not
        a u32, ``flags`` not a u8).
    """
    if not 0 <= frame.can_id <= 0xffffffff:
        raise CanFrameError(f'can_id {frame.can_id!r}')
    if not 0 <= frame.flags <= 0xff:
        raise CanFrameError(f'flags {frame.flags!r}')
    data = bytes(frame.data)
    fault = _rule(len(data), frame.flags)
    if fault is not None:
        raise CanFrameError(fault)
    if frame.can_id & (RTR_FLAG | ERR_FLAG):
        data = b''      # O3: length 0 for RTR and error frames
    return _FRAME.pack(frame.can_id, len(data), frame.flags, data)


def decode(payload: bytes) -> CanFrame:
    """
    The frame of a 72-byte payload (reserved bytes and data past the
    length ignored).

    :raise CanFrameError: the payload breaks a rule.
    """
    fault = check(payload)
    if fault is not None:
        raise CanFrameError(fault)
    can_id, length, flags, data = _FRAME.unpack(payload)
    return CanFrame(can_id, bytes(data[:length]), flags)


# -- SocketCAN ---------------------------------------------------------------

def check_supported() -> None:
    """
    Raise `OSError` (``ENOTSUP``) unless this host can run a SocketCAN
    bridge: Linux with ``socket.AF_CAN`` and ``CAN_RAW``.  Called when a
    bridge is attached (validation time), before any socket exists.
    """
    if not sys.platform.startswith('linux'):
        raise OSError(errno.ENOTSUP,
                      f'SocketCAN needs Linux, not {sys.platform}')
    for name in ('AF_CAN', 'CAN_RAW'):
        if not hasattr(socket, name):
            raise OSError(errno.ENOTSUP, f'socket.{name} is not available')


def socketcan_available(ifname: Optional[str] = None) -> bool:
    """
    True if a SocketCAN bridge can run here: `check_supported` passes
    and a ``CAN_RAW`` socket can be created; with ``ifname``, the
    interface must also exist (it is bound, nothing is sent).  Never
    raises and needs no privilege.
    """
    try:
        check_supported()
        sock = socket.socket(socket.AF_CAN, socket.SOCK_RAW,
                             socket.CAN_RAW)
    except OSError:
        return False
    try:
        if ifname is not None:
            sock.bind((ifname,))
        return True
    except OSError:
        return False
    finally:
        sock.close()


def valid_ifname(ifname: Any) -> bool:
    """A Linux interface name: 1 to 15 bytes, no ``/``, whitespace or
    NUL."""
    if not isinstance(ifname, str) or not ifname or \
       len(ifname.encode('utf-8', 'replace')) >= _IFNAMSIZ:
        return False
    return not any(c in ifname for c in '/\0') and \
        not any(c.isspace() for c in ifname) and ifname not in ('.', '..')


def _default_link(sock: Any, ifname: str) -> Optional[bool]:
    """Whether the interface is up (``IFF_UP`` by SIOCGIFFLAGS), or None
    if the flags cannot be read."""
    # pylint: disable=import-outside-toplevel
    try:
        import fcntl
        ifr = struct.pack(f'{_IFNAMSIZ}sh22x', ifname.encode(), 0)
        out = fcntl.ioctl(sock.fileno(), _SIOCGIFFLAGS, ifr)
        return bool(struct.unpack_from(f'{_IFNAMSIZ}sh', out)[1] & _IFF_UP)
    except (ImportError, OSError, struct.error):
        return None


def _default_mtu(sock: Any, ifname: str) -> Optional[int]:
    """The interface MTU by SIOCGIFMTU, or None if it cannot be read."""
    # pylint: disable=import-outside-toplevel
    try:
        import fcntl
        ifr = struct.pack(f'{_IFNAMSIZ}si20x', ifname.encode(), 0)
        out = fcntl.ioctl(sock.fileno(), _SIOCGIFMTU, ifr)
        return int(struct.unpack_from(f'{_IFNAMSIZ}si', out)[1])
    except (ImportError, OSError, struct.error):
        return None


def to_kernel(payload: bytes, fd_mode: bool) -> Optional[bytes]:
    """
    The SocketCAN write of an O3 payload: a 16-byte ``can_frame`` for a
    classical frame, a 72-byte ``canfd_frame`` (with ``CANFD_FDF``) for
    an FD frame when ``fd_mode``; None for an FD frame without it.
    """
    can_id, length, flags, data = _FRAME.unpack(payload)
    if flags & FLAG_TYPE_FD:
        if not fd_mode:
            return None
        kflags = (flags & (FLAG_BRS | FLAG_ESI)) | _CANFD_FDF
        return _KERNEL_FD.pack(can_id, length, kflags, data[:length])
    return _KERNEL_CLASSIC.pack(can_id, length, data[:length])


def from_kernel(raw: bytes, fd_mode: bool) -> Optional[bytes]:
    """
    The O3 payload of a SocketCAN read, or None for a size this socket
    does not carry (an FD frame without ``fd_mode``, CAN XL, a short
    read) or a length over the frame's maximum.
    """
    if len(raw) == CAN_MTU:
        can_id, length, data = _KERNEL_CLASSIC.unpack(raw)
        flags = 0
    elif len(raw) == CANFD_MTU and fd_mode:
        can_id, length, kflags, data = _KERNEL_FD.unpack(raw)
        flags = (kflags & (FLAG_BRS | FLAG_ESI)) | FLAG_TYPE_FD
    else:
        return None
    if _rule(length, flags) is not None:
        return None
    if can_id & (RTR_FLAG | ERR_FLAG):
        length = 0      # O3: length 0 for RTR and error frames
    return _FRAME.pack(can_id, length, flags, data[:length])


class SocketCanBridge:
    """
    A SocketCAN interface on a CAN segment (module docstring).  Made by
    `CanSegment.attach_socketcan`, which owns it; `close` (also called
    by the segment's and the coordinator's teardown) stops it.

    :param ifname: the interface (default ``vcan0``).
    :param deliver: ``deliver(payload)`` called with each O3 payload
        read from the host, on the reader thread.
    :param ensure_fd: fail `open` unless FD frames can be enabled.
    :param ensure_xl: must be False: CAN XL is never enabled.
    :param error_frames: forward host error frames (default: drop).
    :param socket_factory: ``socket_factory(family, type, proto)``
        returning the socket (tests pass a fake).
    :param mtu_probe: ``mtu_probe(sock, ifname)`` returning the MTU or
        None (default: ``SIOCGIFMTU``).
    :param link_probe: ``link_probe(sock, ifname)`` returning whether
        the interface is up, or None if unknown (default:
        ``SIOCGIFFLAGS``).
    :param retry_s: interval of the link probe while ``down``.
    :param on_closed: called once, with no lock held, when the interface
        went away (state ``closed`` by ``ENODEV``/``ENXIO``).
    """

    # pylint: disable=too-many-instance-attributes

    def __init__(self, ifname: str = DEFAULT_IFNAME, *,
                 deliver: Callable[[bytes], None],
                 ensure_fd: bool = False, ensure_xl: bool = False,
                 error_frames: bool = False,
                 socket_factory: Optional[Callable[..., Any]] = None,
                 mtu_probe: Optional[Callable[[Any, str],
                                              Optional[int]]] = None,
                 link_probe: Optional[Callable[[Any, str],
                                               Optional[bool]]] = None,
                 retry_s: float = DEFAULT_RETRY_S,
                 name: Optional[str] = None,
                 on_closed: Optional[Callable[[], None]] = None):
        # pylint: disable=too-many-arguments
        if ensure_xl:
            raise ValueError('CAN XL is not supported: ensure_xl must be '
                             'False')
        if not valid_ifname(ifname):
            raise ValueError(f'interface name {ifname!r}')
        if not isinstance(retry_s, (int, float)) or isinstance(retry_s, bool) \
           or retry_s <= 0:
            raise ValueError(f'retry_s {retry_s!r}')
        if socket_factory is None:
            check_supported()
            socket_factory = socket.socket
        self.ifname = ifname
        self.name = name or f'socketcan:{ifname}'
        self.ensure_fd = bool(ensure_fd)
        self.error_frames = bool(error_frames)
        self.retry_s = float(retry_s)
        self._deliver = deliver
        self._on_closed = on_closed
        self._factory = socket_factory
        self._mtu_probe = mtu_probe or _default_mtu
        self._link_probe = link_probe or _default_link
        # _lock guards _sock, state, fd_mode, the probe state and the
        # counters; never held across deliver or on_closed
        self._lock = threading.Lock()
        self._sock: Any = None
        self.state = 'closed'
        self.fd_mode = False
        # the last probe could not read the flags: writes are tried
        # while down, a success brings the bridge up
        self._probe_unknown = False
        self._gone = False          # ENODEV/ENXIO seen; on_closed due
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.counters: Dict[str, int] = {
            'rx': 0, 'tx': 0, 'rx_error_dropped': 0, 'rx_bad_size': 0,
            'rx_dropped': 0, 'tx_dropped': 0, 'tx_fd_dropped': 0,
            'tx_down': 0, 'down': 0, 'up_again': 0}

    def __repr__(self) -> str:
        return f'<SocketCanBridge {self.ifname} {self.state}>'

    # -- socket -----------------------------------------------------------

    def _make_socket(self) -> Any:
        """A configured, bound, non-blocking CAN_RAW socket.

        :raise OSError: as the socket calls raise it (``ENODEV``, ...);
            ``EOPNOTSUPP`` when ``ensure_fd`` and FD cannot be enabled.
        """
        family = getattr(socket, 'AF_CAN', 29)
        proto = getattr(socket, 'CAN_RAW', 1)
        sock = self._factory(family, socket.SOCK_RAW, proto)
        fd_mode = False
        try:
            sock.setsockopt(_SOL_CAN_RAW, _CAN_RAW_RECV_OWN_MSGS, 0)
            sock.setsockopt(_SOL_CAN_RAW, _CAN_RAW_ERR_FILTER,
                            0x1fffffff if self.error_frames else 0)
            mtu = self._mtu_probe(sock, self.ifname)
            if mtu is not None and mtu >= CANFD_MTU:
                try:
                    sock.setsockopt(_SOL_CAN_RAW, _CAN_RAW_FD_FRAMES, 1)
                    fd_mode = True
                except OSError as exc:
                    if self.ensure_fd:
                        raise OSError(errno.EOPNOTSUPP,
                                      f'{self.ifname}: enabling CAN FD '
                                      f'failed: {exc}') from exc
                    LOG.warning('%s: enabling CAN FD failed: %s',
                                self.name, exc)
            elif self.ensure_fd:
                raise OSError(errno.EOPNOTSUPP,
                              f'{self.ifname} does not support CAN FD '
                              f'(MTU {mtu})')
            # Linux binds to a down interface too (ENETDOWN comes on
            # the socket); only a missing one fails here
            sock.bind((self.ifname,))
            sock.setblocking(False)
        except BaseException:
            sock.close()
            raise
        self.fd_mode = fd_mode
        return sock

    def open(self) -> 'SocketCanBridge':
        """
        Open and bind the socket.  The state is ``up``, or ``down`` when
        the interface flags say it is down (logged once); a missing
        interface (``ENODEV``) or an unmet ``ensure_fd`` raises.
        """
        sock = self._make_socket()
        link = self._link_probe(sock, self.ifname)
        with self._lock:
            self._sock = sock
            self.state = 'up'
            self._probe_unknown = link is None
            if link is False:
                self._note_down('interface is not up')
        return self

    def start(self) -> 'SocketCanBridge':
        """`open` and `start_reader`."""
        self.open()
        return self.start_reader()

    def start_reader(self) -> 'SocketCanBridge':
        """Start the reader thread (after `open`); once only."""
        if self._thread is not None:
            raise RuntimeError(f'{self.name}: reader already started')
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name=f'{self.name} reader')
        self._thread.start()
        return self

    def set_deliver(self, deliver: Callable[[bytes], None]) -> None:
        """Replace the delivery callback (before `start_reader`)."""
        self._deliver = deliver

    def set_on_closed(self, on_closed: Callable[[], None]) -> None:
        """Replace the ``on_closed`` callback (before `start_reader`)."""
        self._on_closed = on_closed

    def close(self) -> None:
        """Stop the reader and close the socket (state ``closed``).
        Idempotent; ``on_closed`` is not called."""
        self._stop.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(5)
        with self._lock:
            self._close_sock()
            self.state = 'closed'

    def _close_sock(self) -> None:
        """_lock held."""
        sock, self._sock = self._sock, None
        self.fd_mode = False
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass

    def _note_down(self, why: Any) -> None:
        """ENETDOWN or a down flag: keep the socket, log once (_lock
        held)."""
        if self.state != 'up':
            return
        self.state = 'down'
        self.counters['down'] += 1
        LOG.warning('%s: interface is down (%s); frames to the host are '
                    'dropped until it is up again', self.name, why)

    def _note_up(self, why: str) -> None:
        """Back up after a down episode, logged once (_lock held)."""
        if self.state != 'down':
            return
        self.state = 'up'
        self.counters['up_again'] += 1
        LOG.info('%s: interface is up again (%s)', self.name, why)

    def _mark_gone(self, exc: OSError) -> None:
        """ENODEV/ENXIO: closed for good (_lock held)."""
        self._close_sock()
        if self.state != 'closed':
            LOG.warning('%s: interface removed (%s), closing', self.name,
                        exc.strerror or exc)
        self.state = 'closed'
        self._gone = True
        self._stop.set()

    def _fault(self, exc: OSError) -> None:
        """Classify a socket error (_lock held)."""
        if exc.errno == errno.ENETDOWN:
            self._note_down(exc.strerror or exc)
        elif exc.errno in (errno.ENODEV, errno.ENXIO):
            self._mark_gone(exc)
        else:
            LOG.debug('%s: socket error: %s', self.name, exc)

    def _notify_gone(self) -> None:
        """Call ``on_closed`` once after ENODEV/ENXIO (no lock held)."""
        with self._lock:
            due, self._gone = self._gone, False
        if due and self._on_closed is not None:
            try:
                self._on_closed()
            except Exception:  # pylint: disable=broad-except
                LOG.exception('%s: on_closed failed', self.name)

    def retry(self) -> None:
        """
        The link probe while ``down`` (the reader calls it every
        ``retry_s``; tests call it directly): up again when the
        interface flags say so.  Silent while it stays down.
        """
        with self._lock:
            sock = self._sock
            if self.state != 'down' or sock is None:
                return
        link = self._link_probe(sock, self.ifname)
        with self._lock:
            if self._sock is not sock:
                return
            self._probe_unknown = link is None
            if link:
                self._note_up('interface flags')

    # -- traffic ----------------------------------------------------------

    def send(self, payload: bytes) -> bool:
        """
        Write one O3 payload to the host, never blocking; False (and
        counted) if it was dropped.  Called on a session's reader
        thread or at a lockstep barrier.
        """
        try:
            with self._lock:
                return self._send(payload)
        finally:
            self._notify_gone()

    def _send(self, payload: bytes) -> bool:
        """_lock held."""
        if self._sock is None or self.state == 'closed' or \
           (self.state == 'down' and not self._probe_unknown):
            self.counters['tx_down'] += 1
            return False
        raw = to_kernel(payload, self.fd_mode)
        if raw is None:
            self.counters['tx_fd_dropped'] += 1
            return False
        try:
            n = self._sock.send(raw)
        except (BlockingIOError, InterruptedError):
            self.counters['tx_dropped'] += 1
            return False
        except OSError as exc:
            if self.state == 'down' and exc.errno == errno.ENETDOWN:
                self.counters['tx_down'] += 1   # still down: no log
                return False
            self._fault(exc)
            self.counters['tx_dropped'] += 1
            return False
        if n != len(raw):
            self.counters['tx_dropped'] += 1
            return False
        self._note_up('a write succeeded')
        self.counters['tx'] += 1
        return True

    def pump(self, limit: int = _READ_BURST) -> int:
        """
        Read what the socket holds now (at most ``limit`` frames) and
        deliver each valid one; return the number delivered.  The
        reader thread calls it when the socket is readable; tests call
        it directly.
        """
        try:
            return self._pump(limit)
        finally:
            self._notify_gone()

    def _pump(self, limit: int) -> int:
        delivered = 0
        for _ in range(limit):
            with self._lock:
                sock = self._sock
                if self.state == 'closed' or sock is None:
                    return delivered
                try:
                    raw = sock.recv(CANFD_MTU)
                except (BlockingIOError, InterruptedError):
                    return delivered
                except OSError as exc:
                    self._fault(exc)
                    return delivered
                # a frame from the host: the interface is up
                self._note_up('a frame arrived')
                payload = from_kernel(raw, self.fd_mode)
                if payload is None:
                    self.counters['rx_bad_size'] += 1
                    continue
                if raw and _host_can_id(raw) & ERR_FLAG and \
                   not self.error_frames:
                    self.counters['rx_error_dropped'] += 1
                    continue
                self.counters['rx'] += 1
            # outside the lock: delivery sends to sessions
            try:
                self._deliver(payload)
                delivered += 1
            except Exception:  # pylint: disable=broad-except
                LOG.exception('%s: delivery failed', self.name)
                with self._lock:
                    self.counters['rx_dropped'] += 1
        return delivered

    def _run(self) -> None:
        """The reader thread: wait for input, pump, and while ``down``
        probe the link every ``retry_s``; ends at `close` or when the
        interface goes away."""
        next_probe = 0.0
        while not self._stop.is_set():
            with self._lock:
                state, sock = self.state, self._sock
            if state == 'closed' or sock is None:
                break
            try:
                ready, _, _ = select.select([sock], [], [], _POLL_S)
            except (OSError, ValueError):
                ready = [sock]  # closed under us: pump sees the state
            if ready:
                self.pump()
            if state == 'down' or self.state == 'down':
                now = time.monotonic()
                if now >= next_probe:
                    next_probe = now + self.retry_s
                    self.retry()

    def status(self) -> Dict[str, Any]:
        """``ifname``, ``state`` (``up``, ``down``, ``closed``),
        ``fd_mode``, ``error_frames`` and the counters."""
        with self._lock:
            return {'ifname': self.ifname, 'state': self.state,
                    'fd_mode': self.fd_mode,
                    'error_frames': self.error_frames,
                    'counters': dict(self.counters)}


def _host_can_id(raw: bytes) -> int:
    """The ``can_id`` of a SocketCAN read (host byte order)."""
    return int(struct.unpack_from('=I', raw)[0])
