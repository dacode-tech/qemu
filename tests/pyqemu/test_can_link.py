#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# CAN on the pyqemu link, D77 O2 stage B (pyqemu U426):
#
# - the PORT_CAN frame payload (D77 O3): golden 72-byte frames shared
#   with the C codec's unit test (tests/unit/test-can-pyqemu-link-frame.c),
#   the id bits, classical <= 8 / FD <= 64 length gating, unknown flag
#   bits and any size but 72 (CAN XL included) refused, and the
#   SocketCAN can_frame/canfd_frame conversion;
# - the coordinator's SocketCAN bridge (pyqemu.link.can.SocketCanBridge)
#   over an injected fake socket: classical and FD frames both ways,
#   ensure_fd, ensure_xl refused, error frames dropped (or passed when
#   asked), recv_own_msgs off, ENETDOWN -> down/log once/retry, ENODEV
#   -> closed, non-blocking writes, the reader thread and close;
# - the coordinator CanSegment with stub peers' can ports: broadcast to
#   every other port and never back, ERR_MALFORMED payloads dropped and
#   counted, a fake bridge both ways with coordinator-clock stamps, one
#   bridge per interface, composition errors, teardown, backpressure;
#   under lockstep the D-strict order at the barrier, bridge frames
#   included;
# - two child processes, each a PeerLink with a can port on one
#   CanSegment, exchanging classical and FD frames through it;
# - a real vcan0 bridge, only when a vcan0 interface exists and is up
#   (never created here, never sudo).
#
# The codec and fake-socket cases are pure Python and always run; the
# others need the protobuf runtime and the generated schema module
# (meson passes --gendir) and are skipped without them, like
# pyqemu-link.
#
# Usage: test_can_link.py [--gendir <build>] [unittest args]

"""CAN frames, CanSegment and the SocketCAN bridge (pyqemu U426)."""

import argparse
import errno
import json
import logging
import os
import socket
import struct
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

sys.dont_write_bytecode = True
SRCDIR = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.realpath(__file__))))
sys.path[:0] = [SRCDIR, os.path.join(SRCDIR, 'python')]

# pylint: disable=wrong-import-position
from pyqemu.link import can  # noqa: E402  (pure Python)

WAIT = 5.0
Q = 10_000

# pylint: disable=invalid-name,missing-function-docstring
# pylint: disable=protected-access,too-many-public-methods
link = pb = SyncPolicy = ScriptVClock = None
GENDIR = None
SKIP_REASON = 'not set up'

# The golden frames of tests/unit/test-can-pyqemu-link-frame.c
GOLDEN_STD = bytes([0x23, 0x01, 0, 0, 3, 0, 0, 0, 0x11, 0x22, 0x33]) + \
    bytes(61)
GOLDEN_FD = bytes([0xf0, 0xde, 0xbc, 0x9a, 12, 0x11, 0, 0]) + \
    bytes(range(12)) + bytes(52)
GOLDEN_RTR = bytes([0xff, 0x07, 0x00, 0x40]) + bytes(68)


def setup(gendir):
    """Import pyqemu.link and load the schema; return a skip reason."""
    # pylint: disable=import-outside-toplevel,global-statement
    global link, pb, SyncPolicy, ScriptVClock, GENDIR
    try:
        import google.protobuf  # noqa: F401  pylint: disable=unused-import
    except ImportError as exc:
        return f'no protobuf runtime: {exc}'
    try:
        import qemu.qmp  # noqa: F401  pylint: disable=unused-import
    except ImportError as exc:
        return f'no qemu.qmp for the pyqemu package: {exc}'
    if gendir is None:
        return 'no --gendir'
    import pyqemu.link as link_mod
    from pyqemu.sync import SyncPolicy as policy
    from test_vswitch import ScriptVClock as vclock
    link, SyncPolicy, ScriptVClock, GENDIR = link_mod, policy, vclock, gendir
    pb = link.load_schema(gendir)
    return None


def needs_link(cls):
    """Run ``cls`` only once the link runtime is set up."""
    orig = cls.setUp

    def setUp(self):
        if link is None:
            self.skipTest(SKIP_REASON)
        orig(self)
    cls.setUp = setUp
    return cls


def wait_for(predicate, timeout=WAIT):
    end = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > end:
            return False
        time.sleep(0.002)
    return True


def link_threads():
    return [t for t in threading.enumerate()
            if (t.name.startswith('link-') or 'socketcan' in t.name)
            and t.is_alive()]


def classic(can_id, data=b''):
    return can.encode(can.CanFrame(can_id, data))


def fd(can_id, data=b'', brs=True):
    flags = can.FLAG_TYPE_FD | (can.FLAG_BRS if brs else 0)
    return can.encode(can.CanFrame(can_id, data, flags))


# --- the O3 payload ----------------------------------------------------------

class CodecTest(unittest.TestCase):
    """pyqemu.link.can encode/decode/check (D77 O3)."""

    def test_golden(self):
        self.assertEqual(can.encode(can.CanFrame(0x123, b'\x11\x22\x33')),
                         GOLDEN_STD)
        self.assertEqual(
            can.encode(can.CanFrame(0x1abcdef0 | can.EFF_FLAG,
                                    bytes(range(12)),
                                    can.FLAG_TYPE_FD | can.FLAG_BRS)),
            GOLDEN_FD)
        self.assertEqual(can.encode(can.CanFrame(0x7ff | can.RTR_FLAG)),
                         GOLDEN_RTR)
        frame = can.decode(GOLDEN_FD)
        self.assertEqual(frame, can.CanFrame(0x9abcdef0, bytes(range(12)),
                                             0x11))
        self.assertTrue(frame.fd and frame.extended and not frame.error)
        self.assertEqual(frame.ident, 0x1abcdef0)
        self.assertEqual(can.decode(GOLDEN_RTR).ident, 0x7ff)
        self.assertEqual(len(GOLDEN_STD), can.FRAME_SIZE)

    def test_layout(self):
        # little-endian u32 id, u8 length, u8 flags, 2 reserved, data[64]
        raw = can.encode(can.CanFrame(0x81b2c3d4, b'\xaa' * 8))
        can_id, length, flags, res, data = struct.unpack('<IBBH64s', raw)
        self.assertEqual((can_id, length, flags, res),
                         (0x81b2c3d4, 8, 0, 0))
        self.assertEqual(data, b'\xaa' * 8 + bytes(56))
        self.assertTrue(can.decode(raw).extended)
        # reserved bytes and data past the length are ignored on receipt
        tampered = bytearray(GOLDEN_STD)
        tampered[6:8] = b'\xaa\xbb'
        tampered[20] = 0xcc
        self.assertEqual(can.decode(bytes(tampered)),
                         can.CanFrame(0x123, b'\x11\x22\x33'))

    def test_rtr_error_normalised(self):
        # O3: a sender puts RTR and error frames on the wire with length
        # 0 and no data; a receiver takes a length anyway (lenient)
        for can_id in (0x7ff | can.RTR_FLAG, can.ERR_FLAG | 0x4,
                       0x123 | can.EFF_FLAG | can.RTR_FLAG):
            raw = can.encode(can.CanFrame(can_id, b'\xaa' * 8))
            self.assertEqual(raw[4], 0)
            self.assertEqual(raw[8:], bytes(64))
            self.assertEqual(can.decode(raw), can.CanFrame(can_id))
        self.assertEqual(can.encode(can.CanFrame(0x7ff | can.RTR_FLAG,
                                                 b'\1\2')), GOLDEN_RTR)
        lenient = bytearray(GOLDEN_RTR)
        lenient[4] = 2
        self.assertEqual(can.decode(bytes(lenient)).data, b'\0\0')
        # still refused when the length breaks a rule
        with self.assertRaises(can.CanFrameError):
            can.encode(can.CanFrame(can.RTR_FLAG, bytes(9)))

    def test_fd_length_not_dlc(self):
        # any FD length 0..64 is carried, DLC size or not (O3)
        for length in (9, 13, 33, 63):
            raw = can.encode(can.CanFrame(1, bytes(length),
                                          can.FLAG_TYPE_FD))
            self.assertEqual(raw[4], length)
            self.assertEqual(len(can.decode(raw).data), length)

    def test_length_gating(self):
        base = bytearray(can.FRAME_SIZE)
        for length, flags, ok in ((8, 0, True), (9, 0, False),
                                  (9, can.FLAG_TYPE_FD, True),
                                  (64, can.FLAG_TYPE_FD, True),
                                  (65, can.FLAG_TYPE_FD, False),
                                  (255, can.FLAG_TYPE_FD, False)):
            base[4], base[5] = length, flags
            self.assertEqual(can.check(bytes(base)) is None, ok,
                             (length, flags))
        with self.assertRaises(can.CanFrameError):
            can.encode(can.CanFrame(1, bytes(9)))
        with self.assertRaises(can.CanFrameError):
            can.encode(can.CanFrame(1, bytes(65), can.FLAG_TYPE_FD))
        can.encode(can.CanFrame(1, bytes(64), can.FLAG_TYPE_FD))
        self.assertIsInstance(can.CanFrameError('x'), ValueError)

    def test_flags_and_sizes(self):
        base = bytearray(can.FRAME_SIZE)
        for bit in range(8):
            base[5] = 1 << bit
            self.assertEqual(can.check(bytes(base)) is None,
                             bool((1 << bit) & can.FLAGS), bit)
        # 16 (classical can_frame), short, long, CAN XL sized: refused
        for size in (0, 16, 71, 73, 2048 + 12):
            self.assertIsNotNone(can.check(bytes(size)), size)
            with self.assertRaises(can.CanFrameError):
                can.decode(bytes(size))
        for bad in (can.CanFrame(-1), can.CanFrame(1 << 32),
                    can.CanFrame(1, b'', 0x100), can.CanFrame(1, b'', 0x80)):
            with self.assertRaises(can.CanFrameError):
                can.encode(bad)

    def test_kernel_conversion(self):
        # classical: 16-byte can_frame both ways, flags dropped
        raw = can.to_kernel(GOLDEN_STD, False)
        self.assertEqual(raw, struct.pack('=IB3x8s', 0x123, 3,
                                          b'\x11\x22\x33'))
        self.assertEqual(can.from_kernel(raw, True), GOLDEN_STD)
        # FD: canfd_frame with CANFD_FDF, only in FD mode
        self.assertIsNone(can.to_kernel(GOLDEN_FD, False))
        kfd = can.to_kernel(GOLDEN_FD, True)
        self.assertEqual(len(kfd), can.CANFD_MTU)
        self.assertEqual(kfd[5], 0x01 | 0x04)
        self.assertEqual(can.from_kernel(kfd, True), GOLDEN_FD)
        self.assertIsNone(can.from_kernel(kfd, False))
        # a kernel FD frame with only FDF/ESI set: TYPE_FD|ESI here
        kesi = bytearray(kfd)
        kesi[5] = 0x02 | 0x04
        self.assertEqual(can.decode(can.from_kernel(bytes(kesi), True)).flags,
                         can.FLAG_TYPE_FD | can.FLAG_ESI)
        # CAN XL and odd sizes are never converted
        for size in (0, 15, 17, 71, 73, 2060):
            self.assertIsNone(can.from_kernel(bytes(size), True))
        # a classical frame claiming 9 bytes is refused
        self.assertIsNone(can.from_kernel(
            struct.pack('=IB3x8s', 1, 9, b''), True))

    def test_ifname(self):
        for good in ('vcan0', 'can1', 'a' * 15):
            self.assertTrue(can.valid_ifname(good), good)
        for bad in ('', 'a' * 16, 'a/b', 'a b', '.', None, 1, 'a\0'):
            self.assertFalse(can.valid_ifname(bad), bad)


# --- the pyqemu.link export (U436) -------------------------------------------

class ExportTest(unittest.TestCase):
    """The CAN classes exported from pyqemu.link, like EthSegment."""

    def test_exports(self):
        # pylint: disable=import-outside-toplevel
        import pyqemu.link as link_mod
        from pyqemu.link import CanFrame, CanSegment, SocketCanBridge
        for name in ('CanFrame', 'CanSegment', 'SocketCanBridge'):
            self.assertIn(name, link_mod.__all__)
        self.assertIs(link_mod.CanSegment, CanSegment)
        self.assertIs(link_mod.CanFrame, CanFrame)
        self.assertIs(link_mod.SocketCanBridge, SocketCanBridge)
        self.assertIs(CanSegment,
                      sys.modules['pyqemu.link.coordinator'].CanSegment)
        self.assertIs(CanFrame, can.CanFrame)
        self.assertIs(SocketCanBridge, can.SocketCanBridge)
        for name in ('CanFrameError', 'check', 'encode', 'decode',
                     'socketcan_available', '_rule', '_FRAME'):
            self.assertNotIn(name, link_mod.__all__)

    def test_docstring(self):
        # pylint: disable=import-outside-toplevel
        import pyqemu.link as link_mod
        doc = link_mod.__doc__ or ''
        start = doc.index('CAN segments')
        end = doc.index('A foreign simulator', start)
        can_doc = doc[start:end].lower()
        self.assertIn('exported', can_doc)
        self.assertNotIn('not re-exported', can_doc)


# --- the fake SocketCAN socket -----------------------------------------------

# Numeric Linux constants (linux/socket.h, linux/can.h, linux/can/raw.h),
# so the fakes also run where Python has no AF_CAN (not Linux).
AF_CAN = getattr(socket, 'AF_CAN', 29)
CAN_RAW = getattr(socket, 'CAN_RAW', 1)
SOL_CAN_RAW = 101
CAN_RAW_ERR_FILTER = 2
CAN_RAW_RECV_OWN_MSGS = 4
CAN_RAW_FD_FRAMES = 5
CAN_RAW_XL_FRAMES = 7


class FakeNet:
    """
    The fake host interface, modelled on Linux raw CAN sockets: bind
    succeeds on a down interface and leaves ENETDOWN pending on the
    socket; an interface going down leaves ENETDOWN pending too (a read
    reports it once, then EAGAIN); every write to a down interface
    fails with ENETDOWN; coming up again is silent (only the flags
    tell); a removed interface leaves ENODEV pending, unbinds the socket
    and writes fail with ENXIO.  Frames are sent to the host only while
    it is up.
    """

    def __init__(self, mtu=can.CANFD_MTU, up=True):
        self.mtu = mtu
        self.up = up
        self.gone = False
        self.flags_known = True
        self.fd_error = None        # errno of CAN_RAW_FD_FRAMES
        self.sockets = []
        self.flag_reads = 0

    def factory(self, family, kind, proto):
        assert (family, kind, proto) == (AF_CAN, socket.SOCK_RAW, CAN_RAW)
        sock = FakeSocket(self)
        self.sockets.append(sock)
        return sock

    def probe(self, sock, ifname):
        assert ifname and isinstance(sock, FakeSocket)
        return self.mtu

    def link(self, sock, ifname):
        assert ifname and isinstance(sock, FakeSocket)
        self.flag_reads += 1
        return self.up if self.flags_known and not self.gone else None

    def set_up(self, up):
        # the flags change first, as in the kernel: a reader woken by
        # the pending error must not probe the old state
        was, self.up = self.up, up
        if was and not up:
            for sock in self.sockets:
                sock.pend(errno.ENETDOWN)

    def remove(self):
        self.gone = True        # before the wake-up, as set_up
        for sock in self.sockets:
            sock.pend(errno.ENODEV)

    @property
    def last(self):
        return self.sockets[-1]


class FakeSocket:
    """A CAN_RAW socket on FakeNet; a real socketpair end gives the
    reader thread a pollable fd."""

    def __init__(self, net):
        self.net = net
        self.opts = {}
        self.bound = None
        self.blocking = True
        self.closed = False
        self.rx = []
        self.tx = []
        self.err = None             # pending sk_err
        self.send_error = None      # forced errno of the next writes
        self.lock = threading.Lock()
        self._r, self._w = socket.socketpair()

    def setsockopt(self, level, opt, value):
        assert level == SOL_CAN_RAW
        if opt == CAN_RAW_FD_FRAMES and self.net.fd_error:
            raise OSError(self.net.fd_error, os.strerror(self.net.fd_error))
        self.opts[opt] = value

    def bind(self, addr):
        if self.net.gone:
            raise OSError(errno.ENODEV, os.strerror(errno.ENODEV))
        self.bound = addr
        if not self.net.up:
            self.pend(errno.ENETDOWN)

    def setblocking(self, flag):
        self.blocking = flag

    def fileno(self):
        return self._r.fileno()

    def _wake(self):
        if not self.closed:
            self._w.send(b'x')

    def pend(self, err):
        with self.lock:
            self.err = err
        self._wake()

    def host_send(self, raw):
        assert self.net.up and not self.net.gone, 'the host is down'
        with self.lock:
            self.rx.append(raw)
        self._wake()

    def recv(self, size):
        assert not self.blocking and size == can.CANFD_MTU
        with self.lock:
            try:
                self._r.recv(64, socket.MSG_DONTWAIT)
            except (BlockingIOError, OSError):
                pass
            if self.err:
                err, self.err = self.err, None
                raise OSError(err, os.strerror(err))
            if not self.rx:
                raise BlockingIOError(errno.EAGAIN, 'empty')
            return self.rx.pop(0)

    def send(self, raw):
        assert not self.blocking
        err = self.send_error
        if err is None and self.net.gone:
            err = errno.ENXIO
        elif err is None and not self.net.up:
            err = errno.ENETDOWN
        if err:
            raise OSError(err, os.strerror(err))
        self.tx.append(bytes(raw))
        return len(raw)

    def close(self):
        if not self.closed:
            self.closed = True
            self._r.close()
            self._w.close()


class BridgeTest(unittest.TestCase):
    """SocketCanBridge over the fake socket (no protobuf needed)."""

    def bridge(self, net=None, **kwargs):
        self.net = net or FakeNet()
        self.got = []
        b = can.SocketCanBridge(kwargs.pop('ifname', 'vcan0'),
                                deliver=self.got.append,
                                socket_factory=self.net.factory,
                                mtu_probe=self.net.probe,
                                link_probe=self.net.link, **kwargs)
        self.addCleanup(b.close)
        return b

    def test_options_and_fd(self):
        b = self.bridge().open()
        sock = self.net.last
        self.assertEqual(b.state, 'up')
        self.assertTrue(b.fd_mode)
        self.assertEqual(sock.bound, ('vcan0',))
        self.assertFalse(sock.blocking)
        self.assertEqual(sock.opts[CAN_RAW_RECV_OWN_MSGS], 0)
        self.assertEqual(sock.opts[CAN_RAW_ERR_FILTER], 0)
        self.assertEqual(sock.opts[CAN_RAW_FD_FRAMES], 1)
        self.assertNotIn(CAN_RAW_XL_FRAMES, sock.opts)
        # classical and FD frames both ways
        self.assertTrue(b.send(GOLDEN_STD))
        self.assertTrue(b.send(GOLDEN_FD))
        self.assertEqual([len(r) for r in sock.tx], [16, 72])
        sock.host_send(can.to_kernel(GOLDEN_STD, False))
        sock.host_send(can.to_kernel(GOLDEN_FD, True))
        self.assertEqual(b.pump(), 2)
        self.assertEqual(self.got, [GOLDEN_STD, GOLDEN_FD])
        st = b.status()
        self.assertEqual((st['counters']['tx'], st['counters']['rx']), (2, 2))
        b.close()
        self.assertTrue(sock.closed)
        self.assertEqual(b.state, 'closed')
        self.assertFalse(b.send(GOLDEN_STD))

    def test_byte_order(self):
        # the wire is little-endian, the kernel structures host order
        raw = can.to_kernel(GOLDEN_FD, True)
        self.assertEqual(struct.unpack_from('=I', raw)[0], 0x9abcdef0)
        self.assertEqual(raw[4:6], bytes([12, 0x01 | 0x04]))
        self.assertEqual(struct.unpack_from('<I', GOLDEN_FD)[0], 0x9abcdef0)
        native = struct.pack('=IB3x8s', 0x123, 3, b'\x11\x22\x33')
        self.assertEqual(can.to_kernel(GOLDEN_STD, False), native)
        self.assertEqual(can.from_kernel(native, False), GOLDEN_STD)
        # on a big-endian host the two differ; here (sys.byteorder
        # little) they coincide, so only the format is checked
        self.assertEqual(can._KERNEL_CLASSIC.format, '=IB3x8s')
        self.assertEqual(can._KERNEL_FD.format, '=IBB2x64s')
        self.assertEqual(can._FRAME.format, '<IBB2x64s')

    def test_classic_interface(self):
        # MTU 16: no FD; FD frames toward the host are dropped and
        # counted, an FD-sized read is refused
        b = self.bridge(FakeNet(mtu=can.CAN_MTU)).open()
        sock = self.net.last
        self.assertFalse(b.fd_mode)
        self.assertNotIn(CAN_RAW_FD_FRAMES, sock.opts)
        self.assertFalse(b.send(GOLDEN_FD))
        self.assertTrue(b.send(GOLDEN_STD))
        sock.host_send(bytes(72))
        self.assertEqual(b.pump(), 0)
        c = b.status()['counters']
        self.assertEqual((c['tx_fd_dropped'], c['rx_bad_size']), (1, 1))

    def test_ensure_fd(self):
        b = self.bridge(FakeNet(mtu=can.CAN_MTU), ensure_fd=True)
        with self.assertRaises(OSError) as cm:
            b.open()
        self.assertEqual(cm.exception.errno, errno.EOPNOTSUPP)
        self.assertTrue(self.net.last.closed)
        self.assertEqual(b.state, 'closed')
        # the option failing: an error only when ensured
        net = FakeNet()
        net.fd_error = errno.ENOPROTOOPT
        with self.assertRaises(OSError):
            self.bridge(net, ensure_fd=True).open()
        with self.assertLogs('pyqemu.link.can', logging.WARNING):
            b = self.bridge(net).open()
        self.assertEqual((b.state, b.fd_mode), ('up', False))
        # an unknown MTU: FD is not tried
        net = FakeNet(mtu=None)
        self.assertFalse(self.bridge(net).open().fd_mode)

    def test_ensure_xl_refused(self):
        net = FakeNet()
        with self.assertRaises(ValueError):
            can.SocketCanBridge('vcan0', deliver=print, ensure_xl=True,
                                socket_factory=net.factory)
        with self.assertRaises(ValueError):
            can.SocketCanBridge('bad/name', deliver=print,
                                socket_factory=net.factory)
        with self.assertRaises(ValueError):
            can.SocketCanBridge('vcan0', deliver=print, retry_s=0,
                                socket_factory=net.factory)

    def test_error_frames(self):
        b = self.bridge().open()
        sock = self.net.last
        err = struct.pack('=IB3x8s', can.ERR_FLAG | 0x4, 8, bytes(8))
        sock.host_send(err)
        sock.host_send(can.to_kernel(GOLDEN_STD, False))
        self.assertEqual(b.pump(), 1)
        self.assertEqual(self.got, [GOLDEN_STD])
        self.assertEqual(b.status()['counters']['rx_error_dropped'], 1)
        b2 = self.bridge(error_frames=True).open()
        sock = self.net.last
        self.assertEqual(sock.opts[CAN_RAW_ERR_FILTER], 0x1fffffff)
        sock.host_send(err)
        self.assertEqual(b2.pump(), 1)
        # O3: an error frame goes on the wire with length 0
        self.assertEqual(can.decode(self.got[0]),
                         can.CanFrame(can.ERR_FLAG | 0x4))

    def test_rtr_from_host(self):
        # a host RTR frame with a DLC is normalised to length 0 (O3)
        b = self.bridge().open()
        self.net.last.host_send(struct.pack('=IB3x8s', 0x55 | can.RTR_FLAG,
                                            4, b'\xaa' * 8))
        self.assertEqual(b.pump(), 1)
        self.assertEqual(self.got[0][4], 0)
        self.assertEqual(self.got[0][8:], bytes(64))

    def test_enetdown(self):
        # the interface goes down under an open bridge: one ENETDOWN on
        # the read, writes fail; the bridge stays down without flapping
        # and logs once, the socket is kept, and it comes up with the
        # interface flags (logged once)
        b = self.bridge(retry_s=0.05).open()
        sock = self.net.last
        with self.assertLogs('pyqemu.link.can', logging.INFO) as logs:
            self.net.set_up(False)
            self.assertEqual(b.pump(), 0)
            self.assertEqual(b.state, 'down')
            for _ in range(5):
                self.assertFalse(b.send(GOLDEN_STD))
                b.retry()
                self.assertEqual(b.pump(), 0)
                self.assertEqual(b.state, 'down')
            self.net.set_up(True)
            b.retry()
            self.assertEqual(b.state, 'up')
        self.assertEqual([r.levelname for r in logs.records],
                         ['WARNING', 'INFO'])
        self.assertIn('down', logs.output[0])
        self.assertIn('up again', logs.output[1])
        self.assertIs(self.net.last, sock)       # never reopened
        self.assertFalse(sock.closed)
        self.assertEqual(len(self.net.sockets), 1)
        c = b.status()['counters']
        self.assertEqual((c['down'], c['up_again'], c['tx_down']), (1, 1, 5))
        self.assertTrue(b.send(GOLDEN_STD))
        # a write is what notices it first this time
        with self.assertLogs('pyqemu.link.can', logging.WARNING) as logs:
            self.net.set_up(False)
            self.assertFalse(b.send(GOLDEN_STD))
            self.assertFalse(b.send(GOLDEN_STD))
            b.pump()        # the pending read error: no second log
        self.assertEqual(len(logs.records), 1)
        self.assertEqual(b.state, 'down')

    def test_down_at_open(self):
        # Linux binds to a down interface: open succeeds, the flags
        # say down (one log), the pending ENETDOWN is read silently, and
        # a frame from the host is proof it is up again
        net = FakeNet(up=False)
        with self.assertLogs('pyqemu.link.can', logging.INFO) as logs:
            b = self.bridge(net).open()
            self.assertEqual(b.state, 'down')
            self.assertEqual(b.pump(), 0)
            self.assertFalse(b.send(GOLDEN_STD))
            net.set_up(True)
            net.last.host_send(can.to_kernel(GOLDEN_STD, False))
            self.assertEqual(b.pump(), 1)
            self.assertEqual(b.state, 'up')
        self.assertEqual([r.levelname for r in logs.records],
                         ['WARNING', 'INFO'])
        self.assertEqual(len(net.sockets), 1)

    def test_flags_unknown(self):
        # without readable flags a write is the probe: ENETDOWN keeps the
        # bridge down silently, a write that goes through brings it up
        net = FakeNet(up=False)
        net.flags_known = False
        b = self.bridge(net).open()
        self.assertEqual(b.state, 'up')     # nothing says otherwise yet
        with self.assertLogs('pyqemu.link.can', logging.INFO) as logs:
            b.pump()                        # the pending ENETDOWN
            self.assertEqual(b.state, 'down')
            self.assertFalse(b.send(GOLDEN_STD))
            b.retry()
            net.set_up(True)
            self.assertTrue(b.send(GOLDEN_STD))
            self.assertEqual(b.state, 'up')
        self.assertEqual([r.levelname for r in logs.records],
                         ['WARNING', 'INFO'])

    def test_enodev(self):
        net = FakeNet()
        net.gone = True
        with self.assertRaises(OSError) as cm:
            self.bridge(net).open()
        self.assertEqual(cm.exception.errno, errno.ENODEV)
        closed = []
        b = self.bridge(on_closed=lambda: closed.append(1)).open()
        self.net.remove()
        with self.assertLogs('pyqemu.link.can', logging.WARNING) as logs:
            b.pump()
        self.assertIn('removed', logs.output[0])
        self.assertEqual((b.state, closed), ('closed', [1]))
        self.assertTrue(self.net.last.closed)
        b.retry()       # closed for good
        b.pump()
        self.assertEqual((b.state, closed), ('closed', [1]))

    def test_enxio_on_write(self):
        # the interface deleted: the write sees ENXIO (unbound socket)
        closed = []
        b = self.bridge(on_closed=lambda: closed.append(1)).open()
        self.net.gone = True
        with self.assertLogs('pyqemu.link.can', logging.WARNING):
            self.assertFalse(b.send(GOLDEN_STD))
        self.assertEqual((b.state, closed), ('closed', [1]))

    def test_nonblocking_write(self):
        b = self.bridge().open()
        sock = self.net.last
        for err in (errno.EAGAIN, errno.ENOBUFS):
            sock.send_error = err
            self.assertFalse(b.send(GOLDEN_STD))
        self.assertEqual(b.state, 'up')
        self.assertEqual(b.status()['counters']['tx_dropped'], 2)

    def test_reader_thread(self):
        got = threading.Event()
        b = self.bridge(retry_s=0.05)
        b.set_deliver(lambda p: (self.got.append(p), got.set()))
        b.start()
        sock = self.net.last
        sock.host_send(can.to_kernel(GOLDEN_FD, True))
        self.assertTrue(got.wait(WAIT))
        self.assertEqual(self.got, [GOLDEN_FD])
        # down, then back up through the reader's link probe
        with self.assertLogs('pyqemu.link.can', logging.INFO) as logs:
            self.net.set_up(False)
            self.assertTrue(wait_for(lambda: b.state == 'down'))
            reads = self.net.flag_reads
            self.assertTrue(wait_for(lambda: self.net.flag_reads >= reads + 3))
            self.assertEqual(b.state, 'down')
            self.net.set_up(True)
            self.assertTrue(wait_for(lambda: b.state == 'up'))
        self.assertEqual(len(logs.records), 2)
        with self.assertRaises(RuntimeError):
            b.start_reader()
        # the interface removed: the reader ends by itself
        closed = threading.Event()
        b.set_on_closed(closed.set)
        with self.assertLogs('pyqemu.link.can', logging.WARNING):
            self.net.remove()
            self.assertTrue(closed.wait(WAIT))
        start = time.monotonic()
        b.close()
        self.assertLess(time.monotonic() - start, 2)
        self.assertFalse(any(t.is_alive() for t in threading.enumerate()
                             if 'socketcan' in t.name))

    def test_supported(self):
        with mock.patch.object(sys, 'platform', 'darwin'):
            with self.assertRaises(OSError):
                can.check_supported()
            self.assertFalse(can.socketcan_available())
            with self.assertRaises(OSError):
                can.SocketCanBridge('vcan0', deliver=print)
        self.assertIsInstance(can.socketcan_available(), bool)
        self.assertFalse(can.socketcan_available('nosuchcan9'))


# --- the coordinator segment -------------------------------------------------

class Station:
    """A stub peer's can port: records (payload, vtime_ns, grants)."""

    def __init__(self, name, direction='inout'):
        self.name = name
        self.direction = direction
        self.got = []
        self.cond = threading.Condition()
        self.vclock = None

    def on_frame(self, data, vtime_ns):
        with self.cond:
            grants = None if self.vclock is None else self.vclock.grants
            self.got.append((bytes(data), vtime_ns, grants))
            self.cond.notify_all()

    def ports(self):
        return [link.Port('can0', 'can', self.direction,
                          event=self.on_frame)]

    def wait(self, count, timeout=WAIT):
        with self.cond:
            return self.cond.wait_for(lambda: len(self.got) >= count,
                                      timeout)

    def frames(self):
        with self.cond:
            return [d for d, _, _ in self.got]


@needs_link
class SegmentTest(unittest.TestCase):
    """A CAN segment of three stub peers and a fake bridge."""

    def setUp(self):
        self.coord = link.Coordinator(clock=lambda: 777)
        self.seg = self.coord.add_can_segment('bus')
        self.links = []
        self.st = {}
        self.peer = {}
        for i, name in enumerate(('a', 'b', 'c')):
            self.assertEqual(self.seg.attach(name, 'can0'), i)
        for name in ('a', 'b', 'c'):
            self.st[name] = Station(name)
            self.peer[name] = self.start(name)

    def start(self, name, ports=None):
        c_end, p_end = link.socketpair()
        self.coord.attach(c_end)
        peer = link.PeerLink(p_end, name, ports or self.st[name].ports(),
                             clock=lambda: 4242)
        self.links.append(peer)
        return peer.start(WAIT)

    def tearDown(self):
        self.coord.close()
        for peer in self.links:
            peer.close()
        self.assertTrue(wait_for(lambda: not link_threads()),
                        f'threads left: {link_threads()}')

    def port(self, index):
        return self.seg.status()['ports'][index]

    def test_broadcast(self):
        self.assertIs(self.coord.segment('bus'), self.seg)
        self.assertEqual(self.coord.session('a').by_id[1].kind, 'PORT_CAN')
        self.peer['a'].stream_send('can0', GOLDEN_STD)
        self.peer['b'].stream_send('can0', GOLDEN_FD)
        self.assertTrue(self.st['c'].wait(2))
        self.assertTrue(self.st['a'].wait(1))
        self.assertTrue(self.st['b'].wait(1))
        time.sleep(0.05)
        self.assertEqual(self.st['a'].frames(), [GOLDEN_FD])
        self.assertEqual(self.st['b'].frames(), [GOLDEN_STD])
        self.assertEqual(sorted(self.st['c'].frames()),
                         sorted([GOLDEN_STD, GOLDEN_FD]))
        # the originator's stamp, not the coordinator's
        self.assertEqual({v for _, v, _ in self.st['c'].got}, {4242})
        st = self.seg.status()
        self.assertEqual(st['mode'], 'receipt')
        self.assertEqual([(p['rx'], p['tx']) for p in st['ports']],
                         [(1, 1), (1, 1), (0, 2)])

    def test_malformed(self):
        for bad in (bytes(16), bytes(73), bytes([0, 0, 0, 0, 9]) + bytes(67),
                    bytes([0, 0, 0, 0, 0, 0x80]) + bytes(66)):
            self.peer['a'].stream_send('can0', bad)
        self.peer['a'].stream_send('can0', GOLDEN_RTR)
        self.assertTrue(self.st['b'].wait(1))
        self.assertEqual(self.st['b'].frames(), [GOLDEN_RTR])
        st = self.seg.status()
        self.assertEqual(st['counters']['malformed'], 4)
        self.assertEqual(st['ports'][0]['malformed'], 4)
        self.assertEqual(self.coord.session('a').stats['dropped'], 4)
        # an event draws no ERROR: the session stays up
        self.assertFalse(self.coord.session('a').is_down)

    def test_bridge(self):
        net = FakeNet()
        br = self.seg.attach_socketcan('vcan0', socket_factory=net.factory,
                                       mtu_probe=net.probe,
                                       link_probe=net.link, start=False)
        self.assertEqual(self.seg.bridges(), [br])
        sock = net.last
        self.peer['a'].stream_send('can0', GOLDEN_FD)
        self.assertTrue(wait_for(lambda: len(sock.tx) == 1))
        self.assertEqual(can.from_kernel(sock.tx[0], True), GOLDEN_FD)
        # a host frame reaches every peer, stamped with the coordinator
        # clock; the bridge never reads its own write back
        sock.host_send(can.to_kernel(GOLDEN_STD, False))
        self.assertEqual(br.pump(), 1)
        for name in 'abc':
            self.assertTrue(self.st[name].wait(1 if name == 'a' else 2))
        self.assertEqual(self.st['a'].got, [(GOLDEN_STD, 777, None)])
        self.assertEqual(len(sock.tx), 1)
        st = self.seg.status()['ports'][3]
        self.assertEqual((st['rx'], st['tx'], st['up']), (1, 1, True))
        self.assertEqual(st['socketcan']['ifname'], 'vcan0')
        # one bridge per interface per segment
        with self.assertRaises(ValueError):
            self.seg.attach_socketcan('vcan0', socket_factory=net.factory,
                                      mtu_probe=net.probe,
                                      link_probe=net.link, start=False)
        with self.assertRaises(ValueError):
            self.seg.attach_socketcan('vcan1', ensure_xl=True,
                                      socket_factory=net.factory)
        # the same interface on another segment: allowed, warned
        other = self.coord.add_can_segment('bus2')
        with self.assertLogs('pyqemu.link.coordinator', logging.WARNING):
            other.attach_socketcan('vcan0', socket_factory=net.factory,
                                   mtu_probe=net.probe,
                                   link_probe=net.link, start=False)
        # a bridge that is down drops and counts
        with self.assertLogs('pyqemu.link.can', logging.WARNING):
            net.set_up(False)
            br.pump()
        self.peer['b'].stream_send('can0', GOLDEN_STD)
        self.assertTrue(self.st['a'].wait(2))
        self.assertTrue(wait_for(
            lambda: self.seg.status()['ports'][3]['dropped'] == 1))
        self.assertFalse(self.seg.status()['ports'][3]['up'])
        self.coord.close()
        self.assertEqual(br.state, 'closed')
        self.assertTrue(all(s.closed for s in net.sockets))
        with self.assertRaises(ValueError):
            self.coord.add_can_segment('late')

    def test_bridge_removed(self):
        # the interface goes away: the bridge closes and leaves the
        # segment, so the name can be attached again (a new index)
        net = FakeNet()
        br = self.seg.attach_socketcan('vcan0', socket_factory=net.factory,
                                       mtu_probe=net.probe,
                                       link_probe=net.link, start=False)
        with self.assertLogs('pyqemu.link.can', logging.WARNING):
            net.remove()
            br.pump()
        self.assertEqual((br.state, self.seg.bridges()), ('closed', []))
        port = self.seg.status()['ports'][3]
        self.assertFalse(port['up'])
        self.assertNotIn('socketcan', port)
        self.peer['a'].stream_send('can0', GOLDEN_STD)
        self.assertTrue(wait_for(
            lambda: self.seg.status()['ports'][3]['tx'] == 0 and
            self.st['b'].wait(1)))
        net2 = FakeNet()
        br2 = self.seg.attach_socketcan('vcan0',
                                        socket_factory=net2.factory,
                                        mtu_probe=net2.probe,
                                        link_probe=net2.link, start=False)
        self.assertEqual(self.seg.bridges(), [br2])
        self.peer['a'].stream_send('can0', GOLDEN_FD)
        self.assertTrue(wait_for(lambda: len(net2.last.tx) == 1))
        self.assertEqual(self.seg.status()['ports'][4]['tx'], 1)
        # ENXIO on a write removes it the same way
        net2.gone = True
        with self.assertLogs('pyqemu.link.can', logging.WARNING):
            self.peer['a'].stream_send('can0', GOLDEN_STD)
            self.assertTrue(wait_for(lambda: self.seg.bridges() == []))

    def test_bridge_reader_thread(self):
        net = FakeNet()
        self.seg.attach_socketcan('vcan0', socket_factory=net.factory,
                                  mtu_probe=net.probe, link_probe=net.link)
        net.last.host_send(can.to_kernel(GOLDEN_FD, True))
        for name in 'abc':
            self.assertTrue(self.st[name].wait(1))
        # teardown joins the reader (tearDown checks the threads)

    def test_composition(self):
        with self.assertRaises(ValueError):
            self.seg.attach('a', 'can0')        # already linked
        with self.assertRaises(ValueError):
            self.coord.add_can_segment('bus')   # exists
        with self.assertRaises(ValueError):
            self.coord.add_segment('bus')       # one name space
        with self.assertRaises(ValueError):
            self.seg.attach('', 'x')
        with self.assertRaises(ValueError):
            link.Coordinator().add_can_segment('x', max_buffer_frames=0)
        # an eth port on a CAN segment is not bound
        self.seg.attach('e', 'can0')
        self.start('e', [link.Port('can0', 'eth', 'inout',
                                   event=lambda d, v: None)])
        self.assertEqual(self.coord.session('e').by_id, {})
        # a can port on an Ethernet segment is not bound either
        lan = self.coord.add_segment('lan')
        lan.attach('f', 'can0')
        self.start('f', [link.Port('can0', 'can', 'inout',
                                   event=lambda d, v: None)])
        self.assertEqual(self.coord.session('f').by_id, {})

    def test_down_and_backpressure(self):
        self.peer['c'].close()
        self.assertTrue(wait_for(lambda: self.coord.session('c') is None))
        self.peer['a'].stream_send('can0', GOLDEN_STD)
        self.assertTrue(self.st['b'].wait(1))
        self.assertTrue(wait_for(lambda: self.port(2)['dropped'] == 1))
        self.assertFalse(self.port(2)['up'])
        sess = self.coord.session('b')
        with mock.patch.object(type(sess), 'backlog',
                               new_callable=mock.PropertyMock,
                               return_value=self.coord.max_queue_bytes):
            self.peer['a'].stream_send('can0', GOLDEN_STD)
            self.assertTrue(wait_for(lambda: self.port(1)['dropped'] == 1))
        self.assertGreaterEqual(sess.stats['backpressure'], 1)


@needs_link
class LockstepSegmentTest(unittest.TestCase):
    """D-strict: a CAN segment under a clock_synchronized policy."""

    def setUp(self):
        self.fails = []
        self.coord = link.Coordinator(
            sync=SyncPolicy(quantum_ns=Q, claim_timeout_ms=5000),
            time_limit_ns=0, on_fail=self.fails.append)
        self.seg = self.coord.add_can_segment('bus')
        self.links = []
        self.vclocks = []
        self.st = {}
        self.peer = {}
        self.vc = {}
        self.net = FakeNet()

    def compose(self, spec):
        for name, _, _ in spec:
            self.coord.declare(name)
            self.seg.attach(name, 'can0')
        self.bridge = self.seg.attach_socketcan(
            'vcan0', socket_factory=self.net.factory,
            mtu_probe=self.net.probe, link_probe=self.net.link,
            start=False)
        for name, claim, direction in spec:
            station = Station(name, direction)
            vc = ScriptVClock(claim)
            self.vclocks.append(vc)
            station.vclock = vc
            c_end, p_end = link.socketpair()
            self.coord.attach(c_end)
            peer = link.PeerLink(p_end, name, station.ports(), vclock=vc)
            self.links.append(peer)
            peer.start(WAIT)
            self.st[name], self.peer[name], self.vc[name] = station, peer, vc

    def script(self, name, plan):
        peer, vc = self.peer[name], self.vc[name]

        def run(k):
            for step in plan.get(k, ()):
                if callable(step):
                    step()
                    continue
                offset, data, delay = step
                time.sleep(delay)
                vc.at(offset)
                peer.stream_send('can0', data)
        vc.script = run

    def tearDown(self):
        self.coord.close()
        for peer in self.links:
            peer.close()
        for vc in self.vclocks:
            vc.close()
        self.assertTrue(wait_for(lambda: not link_threads()),
                        f'threads left: {link_threads()}')

    def test_strict_order(self):
        # a and b send in quantum 1 (b's arrives first but has the later
        # stamp); a host frame read during quantum 1 is stamped at the
        # last barrier (0) and goes first.  c gets all three at barrier
        # 1, rebased onto its timeline, while it had one grant.
        self.compose([('a', 2000, 'out'), ('b', 50_000, 'out'),
                      ('c', 1000, 'in')])
        fa = classic(0x10, b'a')
        fb = classic(0x20, b'b')
        host = classic(0x30, b'h')

        def host_read():
            self.net.last.host_send(can.to_kernel(host, False))
            self.bridge.pump()
        self.script('a', {1: [(7500, fa, 0.2), host_read]})
        self.script('b', {1: [(2500, fb, 0)]})
        st = self.coord.run_until(2 * Q, timeout=30)
        self.assertIsNone(st['failure'])
        self.assertEqual(self.fails, [])
        self.assertTrue(self.st['c'].wait(3))
        self.assertEqual(self.st['c'].got,
                         [(host, 1000, 1), (fb, 1000 + 2500, 1),
                          (fa, 1000 + 7500, 1)])
        # the host got a's and b's frames at the barrier, in order
        self.assertEqual([can.from_kernel(r, True) for r in self.net.last.tx],
                         [fb, fa])
        seg = self.seg.status()
        self.assertEqual((seg['mode'], seg['buffered']), ('strict', 0))
        self.assertEqual(seg['counters']['buffered_max'], 3)

    def test_discard_on_close(self):
        self.compose([('a', 2000, 'out'), ('c', 1000, 'in')])
        self.coord.run_until(Q, timeout=30)
        self.net.last.host_send(can.to_kernel(GOLDEN_STD, False))
        self.bridge.pump()
        self.assertTrue(wait_for(lambda: self.seg.status()['buffered'] == 1))
        self.coord.close()
        self.assertEqual(self.seg.status()['counters']['discarded'], 1)


# --- two child processes -----------------------------------------------------

@needs_link
class TwoChildTest(unittest.TestCase):
    """Two PeerLink processes on one CanSegment (and a fake bridge)."""

    def test_two_children(self):
        coord = link.Coordinator()
        seg = coord.add_can_segment('bus')
        net = FakeNet()
        seg.attach('p1', 'can0')
        seg.attach('p2', 'can0')
        seg.attach_socketcan('vcan0', socket_factory=net.factory,
                             mtu_probe=net.probe,
                link_probe=net.link, start=False)
        children = []
        try:
            for name in ('p1', 'p2'):
                mine, theirs = socket.socketpair()
                coord.attach(link.SocketTransport(mine, private=True))
                children.append(subprocess.Popen(
                    [sys.executable, os.path.realpath(__file__),
                     '--gendir', GENDIR, '--child', str(theirs.fileno()),
                     '--peer', name],
                    pass_fds=[theirs.fileno()], stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE))
                theirs.close()
            for name in ('p1', 'p2'):
                coord.wait_peer(name, WAIT)
            for child in children:
                child.stdin.write(b'go\n')
                child.stdin.flush()
            reports = []
            for child in children:
                out, _ = child.communicate(timeout=WAIT * 3)
                self.assertEqual(child.returncode, 0, out)
                reports.append(json.loads(out))
        finally:
            coord.close('done')
            for child in children:
                if child.poll() is None:
                    child.kill()
                    child.communicate()
        sent = {r['peer']: r['sent'] for r in reports}
        for r in reports:
            other = 'p2' if r['peer'] == 'p1' else 'p1'
            self.assertEqual(r['got'], sent[other], r['peer'])
        # the bridge saw both children's frames, each child's in order
        tx = [can.from_kernel(raw, True).hex() for raw in net.last.tx]
        self.assertEqual(sorted(tx), sorted(sent['p1'] + sent['p2']))
        self.assertEqual([t for t in tx if t in sent['p1']], sent['p1'])
        st = seg.status()
        self.assertEqual([p['rx'] for p in st['ports']], [3, 3, 0])


def child_frames(peer_id):
    base = 0x100 if peer_id == 'p1' else 0x200
    return [classic(base + 1, b'\x01\x02'),
            fd(base + 2 | can.EFF_FLAG, bytes(range(48))),
            classic(base + 3 | can.RTR_FLAG)]


def child_main(fd_no, peer_id):
    """A child peer: wait for "go", send its frames, collect the other
    child's three, report on stdout."""
    got = []
    cond = threading.Condition()

    def on_frame(data, _vtime):
        with cond:
            got.append(bytes(data).hex())
            cond.notify_all()
    sock = socket.socket(fileno=fd_no)
    peer = link.PeerLink(link.SocketTransport(sock, private=True), peer_id,
                         [link.Port('can0', 'can', 'inout',
                                    event=on_frame)])
    peer.start(WAIT)
    sys.stdin.readline()
    frames = child_frames(peer_id)
    for payload in frames:
        peer.stream_send('can0', payload)
    with cond:
        cond.wait_for(lambda: len(got) >= 3, WAIT * 2)
    peer.close()
    print(json.dumps({'peer': peer_id, 'sent': [f.hex() for f in frames],
                      'got': got}))
    return 0


# --- a real vcan0 ------------------------------------------------------------

@needs_link
class VcanTest(unittest.TestCase):
    """A real vcan0, only if it exists and is up (never created here)."""

    def setUp(self):
        if not can.socketcan_available('vcan0'):
            self.skipTest('no vcan0 interface (create one with "ip link '
                          'add vcan0 type vcan"; this test never does)')
        # binding works on a down interface too: read IFF_UP
        try:
            with open('/sys/class/net/vcan0/flags', encoding='ascii') as f:
                up = int(f.read().strip(), 16) & 0x1
        except (OSError, ValueError):
            up = 0
        if not up:
            self.skipTest('vcan0 is not up ("ip link set vcan0 up"; this '
                          'test never does)')

    def test_vcan(self):
        coord = link.Coordinator()
        seg = coord.add_can_segment('bus')
        seg.attach('a', 'can0')
        station = Station('a')
        try:
            br = seg.attach_socketcan('vcan0')
        except OSError as exc:
            coord.close()
            self.skipTest(f'vcan0 not usable: {exc}')
        if br.state != 'up':
            coord.close()
            self.skipTest(f'vcan0 bridge is {br.state}')
        host = socket.socket(socket.AF_CAN, socket.SOCK_RAW, socket.CAN_RAW)
        try:
            host.setsockopt(socket.SOL_CAN_RAW, socket.CAN_RAW_FD_FRAMES, 1)
            host.bind(('vcan0',))
            host.settimeout(WAIT)
            c_end, p_end = link.socketpair()
            coord.attach(c_end)
            peer = link.PeerLink(p_end, 'a', station.ports()).start(WAIT)
            peer.stream_send('can0', GOLDEN_STD)
            self.assertEqual(can.from_kernel(host.recv(72), True),
                             GOLDEN_STD)
            if br.fd_mode:
                peer.stream_send('can0', GOLDEN_FD)
                self.assertEqual(can.from_kernel(host.recv(72), True),
                                 GOLDEN_FD)
            host.send(can.to_kernel(GOLDEN_STD, False))
            self.assertTrue(station.wait(1))
            self.assertEqual(station.frames(), [GOLDEN_STD])
            peer.close()
        finally:
            host.close()
            coord.close()


def main():
    global SKIP_REASON  # pylint: disable=global-statement
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--gendir', help='protoc --python_out directory')
    parser.add_argument('--child', type=int, help=argparse.SUPPRESS)
    parser.add_argument('--peer', help=argparse.SUPPRESS)
    args, rest = parser.parse_known_args()
    reason = setup(args.gendir)
    if args.child is not None:
        if reason:
            print(reason, file=sys.stderr)
            sys.exit(1)
        sys.exit(child_main(args.child, args.peer))
    if reason:
        SKIP_REASON = reason
        print(f'SKIP (link cases): {reason}', file=sys.stderr)
    unittest.main(argv=[sys.argv[0]] + rest, verbosity=2)


if __name__ == '__main__':
    main()
