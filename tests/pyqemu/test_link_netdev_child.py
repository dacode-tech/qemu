#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# The E3 x-pyqemu-link netdev in a pyqemu child (U494, D92 Q8 T2; D51-D56):
# a guest NIC of a spawned pyqemu-board child on an Ethernet segment of
# the coordinator in this process.  test_link_netdev.py covers the
# netdev of a stock qemu-system-arm with no guest; this covers what it
# could not: the backend inside the pyqemu extension, made by
# Machine.add_chardev + Machine.add_netdev in a construction hook, with
# a real NIC (stm32mp1-eth, U491) driven by a guest.
#
# - The chardev: the child's build makes a Unix socket *server* chardev
#   (Machine.add_chardev(kind='socket'): a server that does not wait) in
#   a 0700 directory of this test, and the x-pyqemu-link netdev on it
#   with auth=none; this process connects to it once the child runs and
#   attaches the connection to the Coordinator (Coordinator.attach of a
#   private transport).  The netdev's session starts on the chardev's
#   OPENED; nothing crosses the spawn but the path.
# - nic + EthSegment + stub peer: a minimal machine (link_eth_build.nic)
#   whose guest programs the NIC, polls the PHY link (down until the
#   session is up: the netdev starts link-down and the NIC realizes
#   down with it, D94; WELCOME brings it up), waits for a first
#   received frame (GO, sent by the stub once the session is up),
#   sends a broadcast that the
#   segment floods to the Python stub peer, and receives the stub's
#   unicast answer through the NIC's RX DMA; the frames are compared
#   byte for byte, and the netdev's and the segment's counters are
#   checked.
# - T2 with a mock host: the same NIC, the segment with a U328 uplink
#   (EthSegment.attach_uplink with "tap,ifname=..." and a launcher that
#   plays the uplink's QEMU child: an ARP and ICMP echo responder on the
#   uplink's stream socket instead of a host tap).  The guest's ARP
#   request and ping cross NIC -> E3 -> segment -> uplink and the
#   replies come back.  No privilege, no host network.
# - T2 with slirp (explicit slirp=True, restrict=on, ipv6=off), with
#   --binary a qemu-system-* that has slirp: the guest's ARP request for
#   10.0.2.2 answered by slirp in a real uplink child.  Skipped without
#   slirp.
# - the DK2 board (arm target only; pinned ST SVD from the user input
#   cache or PYQEMU_STM32MP157_SVD, else skipped):
#   construct(eth={'kind': 'x-pyqemu-link', 'chardev': ...})
#   in a hook that made the chardev first; the session comes up, the
#   netdev is the NIC's peer with the board MAC, and a frame of the stub
#   reaches the netdev (no guest driver: the binding only).
#
# Never a real tap or bridge, never sudo.  The T1/T2 host runs are
# manual (.agents/knowledge/patterns/stm32mp1-ethernet.md section 11).
#
# Needs a --enable-pyqemu-link build (the netdev is in the extension),
# the protobuf runtime and the generated schema; exits 77 (skip) when no
# scenario could run.
#
# Usage: test_link_netdev_child.py --pkgdir <build>/pyqemu --gendir <build>
#            [--module qemu._qemu_<target>]
#            [--binary <qemu-system-<target>>] [-k name]

import argparse
import os
import queue
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import traceback

try:
    import pytest
except ImportError:  # the meson run
    pytest = None

PKGDIR = os.environ.get('PYQEMU_PKGDIR')
GENDIR = os.environ.get('PYQEMU_LINK_GENDIR')
MODULE = os.environ.get('PYQEMU_MODULE', 'qemu._qemu_arm')
BINARY = os.environ.get('PYQEMU_QEMU_BINARY')
sys.dont_write_bytecode = True
# and the spawned children (they import link_eth_build from TESTS)
os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
TESTS = os.path.dirname(os.path.abspath(__file__))
SRCROOT = os.path.dirname(os.path.dirname(TESTS))
for _path in (SRCROOT, os.path.join(SRCROOT, 'python'), TESTS):
    if _path not in sys.path:
        sys.path.append(_path)

# pylint: disable=wrong-import-position
import link_eth_build as eb  # noqa: E402  (pure Python)

#: a local copy of the pinned ST SVD (as test_stm32mp157c_dk2.py)
SVD_ENV = 'PYQEMU_STM32MP157_SVD'
SANITIZER_REPORTS = ('ERROR: AddressSanitizer', 'ERROR: LeakSanitizer',
                     'runtime error:')
TIMEOUT = 60
WAIT = 20.0

link = sync = None   # pyqemu.link and pyqemu.sync, once usable

# pylint: disable=missing-function-docstring,global-statement


def _target():
    return MODULE.split('_qemu_', 1)[-1]


def _link_built():
    """Whether the build tree configured --enable-pyqemu-link."""
    try:
        with open(os.path.join(GENDIR, 'config-host.h'),
                  encoding='utf-8') as f:
            return re.search(r'^#define CONFIG_PYQEMU_LINK\b', f.read(),
                             re.M) is not None
    except OSError:
        return False


def _machine_reason():
    global link, sync
    try:
        import google.protobuf  # noqa: F401  pylint: disable=W0611,C0415
    except ImportError as exc:
        return f'no protobuf runtime: {exc}'
    if not GENDIR:
        return 'PYQEMU_LINK_GENDIR (or --gendir) is not set'
    if not hasattr(socket, 'SO_PEERCRED'):
        # Child.attach checks the chardev server's uid
        return 'no SO_PEERCRED on this host'
    if not _link_built():
        return 'the build has no x-pyqemu-link (--enable-pyqemu-link)'
    # pylint: disable=import-outside-toplevel
    import pyqemu.link as link_mod
    import pyqemu.sync as sync_mod
    try:
        link_mod.load_schema(GENDIR)
    except link_mod.SchemaUnavailable as exc:
        return f'no schema: {exc}'
    link, sync = link_mod, sync_mod
    if not PKGDIR:
        return 'PYQEMU_PKGDIR (the <build>/pyqemu directory) is not set'
    if _target() not in ('arm', 'aarch64'):
        return 'the scenarios use an Arm CPU'
    return None


def machine(fn):
    fn.machine = True
    if pytest is not None:
        reason = _machine_reason()
        fn = pytest.mark.skipif(reason is not None, reason=str(reason))(fn)
    return fn


if pytest is not None:
    Skip = pytest.skip.Exception
else:
    class Skip(Exception):
        """A scenario's own prerequisite is missing."""


def mac_str(mac):
    if isinstance(mac, str):
        return mac
    return ':'.join(f'{b:02x}' for b in mac)


# --- Frames ------------------------------------------------------------------

BCAST = b'\xff' * 6
NIC_MAC = eb.mac_bytes(eb.MAC)
STUB_MAC = bytes([0x52, 0x54, 0, 0xab, 0xcd, 0xef])
HOST_MAC = bytes([0x52, 0x54, 0, 0, 0x02, 0x01])
NIC_IP = bytes([192, 0, 2, 2])
HOST_IP = bytes([192, 0, 2, 1])
SLIRP_NIC_IP = bytes([10, 0, 2, 15])
SLIRP_HOST_IP = bytes([10, 0, 2, 2])
SLIRP_HOST_MAC = bytes([0x52, 0x55, 10, 0, 2, 2])


def pad(data):
    return data + bytes(max(0, 60 - len(data)))


def frame(dst, src, payload):
    return pad(dst + src + b'\x88\xb5' + payload)


def arp(op, sha, spa, tha, tpa):
    """An Ethernet ARP frame (op 1 request, 2 reply)."""
    dst = BCAST if op == 1 else tha
    return pad(dst + sha + b'\x08\x06' +
               struct.pack('>HHBBH', 1, 0x0800, 6, 4, op) +
               sha + spa + tha + tpa)


def csum(data):
    if len(data) % 2:
        data += b'\0'
    s = sum(struct.unpack(f'>{len(data) // 2}H', data))
    while s >> 16:
        s = (s & 0xffff) + (s >> 16)
    return ~s & 0xffff


def ipv4(src, dst, proto, payload, ident=0x494):
    head = struct.pack('>BBHHHBBH4s4s', 0x45, 0, 20 + len(payload), ident,
                       0, 64, proto, 0, src, dst)
    head = head[:10] + struct.pack('>H', csum(head)) + head[12:]
    return head + payload


def icmp_echo(kind, ident, seq, data):
    msg = struct.pack('>BBHHH', kind, 0, 0, ident, seq) + data
    return msg[:2] + struct.pack('>H', csum(msg)) + msg[4:]


def ping(dst_mac, src_mac, src_ip, dst_ip, kind=8, ident=0x494, seq=1,
         data=b'pyqemu U494 T2'):
    return pad(dst_mac + src_mac + b'\x08\x00' +
               ipv4(src_ip, dst_ip, 1, icmp_echo(kind, ident, seq, data)))


def respond(data):
    """The mock host: the reply to an ARP request or an ICMP echo
    request for HOST_IP, or None."""
    if len(data) < 42 or data[6:12] == HOST_MAC:
        return None
    src = data[6:12]
    if data[12:14] == b'\x08\x06' and data[20:22] == b'\0\x01' and \
       data[38:42] == HOST_IP:
        return arp(2, HOST_MAC, HOST_IP, src, data[28:32])
    if data[12:14] == b'\x08\x00' and data[0:6] == HOST_MAC and \
       data[23] == 1 and data[30:34] == HOST_IP and data[34] == 8:
        ihl = (data[14] & 0xf) * 4
        total = struct.unpack('>H', data[16:18])[0]
        msg = data[14 + ihl:14 + total]
        reply = icmp_echo(0, *struct.unpack('>HH', msg[4:8]), msg[8:])
        return pad(src + HOST_MAC + b'\x08\x00' +
                   ipv4(HOST_IP, data[26:30], 1, reply))
    return None


# --- The mock uplink child (EthUplink launcher=) ----------------------------

class MockHostProc:
    """The process surface EthUplink uses, of a MockHost."""

    pid = 0
    stderr = None

    def __init__(self, host):
        self.host = host
        self.returncode = None
        self.gone = threading.Event()

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        if not self.gone.wait(timeout):
            raise subprocess.TimeoutExpired('mock host', timeout)
        return self.returncode

    def terminate(self):
        self.exit(-15)

    def kill(self):
        self.exit(-9)

    def exit(self, code):
        if self.returncode is None:
            self.returncode = code
        self.host.close()
        self.gone.set()


class MockHost:
    """
    Plays the uplink's QEMU child (pyqemu.link.uplink: "-netdev
    <backend>,id=uplink" hub-joined to a "stream" netdev on an inherited
    descriptor): answers the QMP handshake, then is the host behind the
    tap: `respond` on every frame from the segment.  ``frames`` records
    them.
    """

    def __init__(self):
        self.argv = None
        self.frames = []
        self.socks = []
        self.proc = None

    def __call__(self, argv, pass_fds):
        self.argv = list(argv)
        data_fd = int(next(a for a in argv if 'addr.str=' in a)
                      .rsplit('=', 1)[1])
        qmp_fd = int(next(a for a in argv if a.startswith('socket,id=qmp'))
                     .rsplit('=', 1)[1])
        assert {data_fd, qmp_fd} <= set(pass_fds)
        # dup'ed: the uplink closes its own copies once launched
        data = socket.socket(fileno=os.dup(data_fd))
        qmp = socket.socket(fileno=os.dup(qmp_fd))
        self.socks = [data, qmp]
        self.proc = MockHostProc(self)
        qmp.sendall(b'{"QMP": {"version": {}, "capabilities": []}}\r\n')
        threading.Thread(target=self._qmp, args=(qmp,), daemon=True).start()
        threading.Thread(target=self._serve, args=(data,),
                         daemon=True).start()
        return self.proc

    @staticmethod
    def _qmp(qmp):
        try:
            qmp.makefile('rb').readline()
            qmp.sendall(b'{"return": {}}\r\n')
        except OSError:
            pass

    def _serve(self, data):
        f = data.makefile('rb')
        try:
            while True:
                head = f.read(4)
                if len(head) < 4:
                    return
                body = f.read(struct.unpack('>I', head)[0])
                self.frames.append(body)
                reply = respond(body)
                if reply is not None:
                    data.sendall(struct.pack('>I', len(reply)) + reply)
        except (OSError, ValueError):
            return

    def close(self):
        for sock in self.socks:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            sock.close()


# --- The child ---------------------------------------------------------------

def board():
    # pylint: disable=import-outside-toplevel
    import pyqemu.board
    return pyqemu.board


class Child:
    """A spawned child of a link_eth_build hook with its x-pyqemu-link
    chardev at a path in a fresh 0700 directory."""

    def __init__(self, build, **build_args):
        self.dir = tempfile.mkdtemp(prefix='pyqemu-u494-')
        os.chmod(self.dir, 0o700)
        self.path = os.path.join(self.dir, 'eth.sock')
        self.p = None
        try:
            self.p = board().Machine.spawn(
                _target(), f'link_eth_build:{build}',
                cpus=2 if build == 'dk2' else 1,
                pythonpath=[PKGDIR, SRCROOT, TESTS],
                launch_timeout=TIMEOUT, shutdown_timeout=TIMEOUT,
                build_args={'path': self.path, **build_args})
        except BaseException:
            shutil.rmtree(self.dir, True)
            raise

    def attach(self, coord):
        """
        Connect to the child's chardev and attach the connection to
        ``coord``: the netdev's session starts.  The server must be this
        uid (SO_PEERCRED); the directory is 0700, so the transport is
        private and auth=none is accepted.
        """
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.settimeout(WAIT)
            sock.connect(self.path)
            sock.settimeout(None)
            fmt = 'iII'
            _, uid, _ = struct.unpack(fmt, sock.getsockopt(
                socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize(fmt)))
            assert uid == os.getuid(), uid
        except BaseException:
            sock.close()
            raise
        return coord.attach(link.SocketTransport(sock, private=True))

    def hmp(self, line):
        return self.p.qmp('human-monitor-command',
                          **{'command-line': line})

    def words(self, addr, n):
        out = self.hmp(f'xp /{n}wx {addr:#x}')
        return [int(w, 16) for line in out.splitlines() if ':' in line
                for w in line.split(':', 1)[1].split()]

    def read(self, addr, size):
        data = b''.join(struct.pack('<I', w)
                        for w in self.words(addr, (size + 3) // 4))
        return data[:size]

    def info(self, name):
        """The counters of an x-pyqemu-link netdev from info network."""
        text = self.hmp('info network')
        m = re.search(rf'{name}: index=\d+,type=x-pyqemu-link,(\S.*)',
                      text)
        assert m, text
        out = {}
        for item in m.group(1).strip().split(' '):
            key, _, value = item.partition('=')
            out[key] = int(value) if value.isdigit() else value
        return out

    def received(self, i):
        """RX descriptor i's frame (the driver's buffer, its length)."""
        rdes3 = self.words(eb.RX_RING + 16 * i + 12, 1)[0]
        assert not rdes3 & eb.OWN, hex(rdes3)
        assert rdes3 & (eb.FD | eb.LD) == eb.FD | eb.LD, hex(rdes3)
        return self.read(eb.RX_BUF + i * eb.BUF_SLOT, rdes3 & 0x7fff)

    def wait_done(self):
        wait_for(lambda: self.words(eb.RESULT, 1)[0] == eb.DONE,
                 what=lambda: f'the driver (step at '
                 f'{self.words(eb.RESULT + 4, 1)[0]:#x})')

    def close(self):
        if self.p is not None:
            self.p.close()
            check_exit(self.p)

    def kill(self):
        if self.p is not None:
            self.p.kill()
        shutil.rmtree(self.dir, True)


def wait_for(pred, timeout=WAIT, what='condition'):
    end = time.monotonic() + timeout
    while not pred():
        if time.monotonic() > end:
            raise AssertionError(f'timeout waiting for '
                                 f'{what() if callable(what) else what}')
        time.sleep(0.02)


def check_exit(p, code=0):
    assert p.exitcode == code, (p.exitcode, p.output)
    assert not any(r in (p.output or '') for r in SANITIZER_REPORTS), \
        p.output


class Station:
    """A stub peer's eth port: (data, vtime_ns) of each event."""

    def __init__(self):
        self.got = queue.Queue()

    def event(self, data, vtime_ns):
        self.got.put((bytes(data), vtime_ns))


def stub(coord, peer_id='stub'):
    station = Station()
    mine, theirs = link.socketpair()
    coord.attach(theirs)
    peer = link.PeerLink(mine, peer_id, [link.Port(
        'eth', 'eth', 'inout', event=station.event)])
    peer.start()
    return peer, station


#: the first frame the NIC driver waits for (link_eth_build.GO_STEP)
GO = frame(BCAST, STUB_MAC, b'U494 go')


def go(child, peer):
    """Once the netdev's session is up, the stub broadcasts GO."""
    wait_for(lambda: child.info(eb.NETDEV)['state'] == 'up',
             what='the netdev session')
    peer.stream_send('eth', GO)


def coordinator():
    return link.Coordinator(sync=sync.SyncPolicy('performance'),
                            heartbeat_ms=200)


# --- Scenarios ---------------------------------------------------------------

@machine
def test_nic_segment_stub():
    """The NIC of a pyqemu child on E3 -> EthSegment -> a Python peer."""
    coord = coordinator()
    child = peer = None
    try:
        seg = coord.add_segment('lan')
        seg.attach('nic', 'eth')
        seg.attach('stub', 'eth')
        peer, station = stub(coord)
        hello = frame(BCAST, NIC_MAC, b'U494 hello')
        child = Child('nic', frames=[hello.hex()])
        # the guest waits in the PHY link poll: the netdev starts
        # link-down and the NIC realized link-down with it (D94)
        wait_for(lambda: child.words(eb.RESULT + 4, 1)[0] ==
                 eb.TABLE + 16 * eb.LINK_STEP,
                 what='the guest to reach the PHY link poll')
        assert child.words(eb.RESULT, 1)[0] != eb.DONE
        time.sleep(0.2)
        assert child.words(eb.RESULT + 4, 1)[0] == \
            eb.TABLE + 16 * eb.LINK_STEP, 'the guest left the link poll'
        # nothing is sent before the session
        info = child.info(eb.NETDEV)
        assert (info['state'], info['tx'], info['tx_drop']) == \
            ('idle', 0, 0), info
        sess = child.attach(coord)
        coord.wait_peer('nic', WAIT)
        assert sess.peer_kind == 'PEER_QEMU'
        assert sess.caps == {'port.stream': 1}
        decl = sess.decls['eth']
        assert (decl.kind, decl.dir) == ('PORT_ETH', 'DIR_INOUT')
        go(child, peer)
        # the guest's broadcast, flooded to the stub, stamped with the
        # child's virtual clock
        data, vtime = station.got.get(timeout=WAIT)
        assert data == hello, data.hex()
        assert vtime > 0
        # the stub's unicast answer, through the NIC's RX DMA
        reply = frame(NIC_MAC, STUB_MAC, b'U494 reply')
        peer.stream_send('eth', reply)
        child.wait_done()
        assert child.received(0) == GO
        assert child.received(1) == reply
        info = child.info(eb.NETDEV)
        assert (info['state'], info['tx'], info['rx'], info['tx_drop'],
                info['rx_drop']) == ('up', 1, 2, 0, 0), info
        # the NIC is the netdev's peer
        text = child.hmp('info network')
        assert re.search(r'stm32mp1-eth\.0: index=\d+,type=nic,'
                         rf'model=stm32mp1-eth,macaddr={eb.MAC}\r?\n'
                         rf' \\ {eb.NETDEV}: index=\d+,type=x-pyqemu-link',
                         text), text
        ports = seg.status()['ports']
        assert [(p['peer'], p['up']) for p in ports] == \
            [('nic', True), ('stub', True)], ports
        macs = {mac_str(e['mac']): e['peer'] for e in seg.mac_table()}
        assert macs.get(eb.MAC) == 'nic', macs
        child.close()
        # the child's netdev ended the session with BYE at its cleanup
        assert sess.wait_down(WAIT)
        assert 'bye' in (sess.down_reason or ''), sess.down_reason
    finally:
        if child is not None:
            child.kill()
        if peer is not None:
            peer.close()
        coord.close()


def t2(netdev, frames, launcher=None, binary=None, slirp=False):
    """The T2 chain with an uplink: a stub peer sends the go, the NIC
    child sends ``frames``, each answered once; return (the received
    answers, the uplink, the segment status)."""
    coord = coordinator()
    child = peer = None
    try:
        seg = coord.add_segment('lan')
        seg.attach('nic', 'eth')
        seg.attach('stub', 'eth')
        peer, _ = stub(coord)
        opts = {'binary': binary or 'qemu-system-mock', 'slirp': slirp}
        if launcher is not None:
            opts['launcher'] = launcher
        up = seg.attach_uplink(netdev, **opts)
        child = Child('nic', frames=[f.hex() for f in frames])
        child.attach(coord)
        coord.wait_peer('nic', WAIT)
        go(child, peer)
        child.wait_done()
        got = [child.received(i + 1) for i in range(len(frames))]
        info = child.info(eb.NETDEV)
        assert (info['tx'], info['rx']) == \
            (len(frames), len(frames) + 1), info
        status = seg.status()
        child.close()
        return got, up, status
    finally:
        if child is not None:
            child.kill()
        if peer is not None:
            peer.close()
        coord.close()


@machine
def test_t2_mock_host():
    """T2: NIC -> E3 -> EthSegment -> U328 uplink -> a mock host (ARP,
    ping), the uplink's tap child replaced by a responder."""
    host = MockHost()
    req = arp(1, NIC_MAC, NIC_IP, bytes(6), HOST_IP)
    echo = ping(HOST_MAC, NIC_MAC, NIC_IP, HOST_IP)
    got, up, status = t2('tap,ifname=tap-dk2,script=no,downscript=no',
                         [req, echo], launcher=host)
    assert '-netdev' in host.argv and \
        'tap,ifname=tap-dk2,script=no,downscript=no,id=uplink' in \
        host.argv, host.argv
    # the host saw the go (a flood) and the guest's two frames
    assert host.frames[-2:] == [req, echo], \
        [f.hex() for f in host.frames]
    assert got[0] == arp(2, HOST_MAC, HOST_IP, NIC_MAC, NIC_IP), got[0].hex()
    assert got[1] == ping(NIC_MAC, HOST_MAC, HOST_IP, NIC_IP, kind=0), \
        got[1].hex()
    assert status['repeatable'] is False, status
    upl = [p for p in status['ports'] if p['peer'] is None]
    assert len(upl) == 1 and upl[0]['uplink']['counters']['rx'] >= 2, \
        status
    # Coordinator.close took the uplink down
    assert up.status()['state'] != 'up', up.status()


def slirp_reason():
    if not BINARY:
        return 'no --binary'
    if not shutil.which(BINARY) and not os.access(BINARY, os.X_OK):
        return f'{BINARY} is not executable'
    out = subprocess.run([BINARY, '-M', 'none', '-netdev', 'help'],
                         capture_output=True, text=True, timeout=30,
                         check=False).stdout
    if 'user' not in out.split():
        return f'no slirp ("user" netdev) in {BINARY}'
    return None


@machine
def test_t2_slirp():
    """T2 with an explicit slirp uplink (restrict=on, ipv6=off): the
    guest's ARP request for 10.0.2.2 answered by slirp."""
    reason = slirp_reason()
    if reason:
        raise Skip(reason)
    req = arp(1, NIC_MAC, SLIRP_NIC_IP, bytes(6), SLIRP_HOST_IP)
    got, _, _ = t2('user,restrict=on,ipv6=off', [req], binary=BINARY,
                   slirp=True)
    assert got[0][:42] == arp(2, SLIRP_HOST_MAC, SLIRP_HOST_IP, NIC_MAC,
                              SLIRP_NIC_IP)[:42], got[0].hex()


def svd_reason():
    # pylint: disable=import-outside-toplevel
    from pyqemu.catalogue import InputCache, ProvenanceError
    from pyqemu.machines import stm32mp157c_dk2 as dk2
    try:
        dk2.load_svd(InputCache.user(allow_fetch=False),
                     local=os.environ.get(SVD_ENV) or None)
    except ProvenanceError as exc:
        return f'no STM32MP157 SVD: {exc}'
    return None


@machine
def test_dk2_segment():
    """The DK2 board's NIC on E3 -> EthSegment: the binding and the
    session (no guest driver)."""
    if _target() != 'arm':
        raise Skip('the DK2 board IR is for the arm target')
    reason = svd_reason()
    if reason:
        raise Skip(reason)
    coord = coordinator()
    child = peer = None
    try:
        seg = coord.add_segment('lan')
        seg.attach('dk2', 'eth')
        seg.attach('stub', 'eth')
        peer, _ = stub(coord)
        child = Child('dk2', svd_local=os.environ.get(SVD_ENV) or None)
        sess = child.attach(coord)
        coord.wait_peer('dk2', WAIT)
        assert sess.decls['eth'].kind == 'PORT_ETH'
        wait_for(lambda: child.info('eth0')['state'] == 'up',
                 what='the session')
        text = child.hmp('info network')
        assert re.search(r'stm32mp1-eth\.0: index=\d+,type=nic,'
                         r'model=stm32mp1-eth,macaddr=52:54:00:d2:00:12'
                         r'\r?\n \\ eth0: index=\d+,type=x-pyqemu-link',
                         text), text
        # a broadcast of the stub reaches the netdev (the NIC's receiver
        # is off: no driver)
        peer.stream_send('eth', frame(BCAST, STUB_MAC, b'U494 dk2'))
        wait_for(lambda: child.info('eth0')['rx'] +
                 child.info('eth0')['rx_drop'] == 1, what='the frame')
        child.close()
        assert sess.wait_down(WAIT)
    finally:
        if child is not None:
            child.kill()
        if peer is not None:
            peer.close()
        coord.close()


def main():
    global PKGDIR, GENDIR, MODULE, BINARY
    parser = argparse.ArgumentParser()
    parser.add_argument('--pkgdir', default=PKGDIR)
    parser.add_argument('--gendir', default=GENDIR)
    parser.add_argument('--module', default=MODULE)
    parser.add_argument('--binary', default=BINARY)
    parser.add_argument('-k', dest='only', default=None)
    args = parser.parse_args()
    PKGDIR, GENDIR, MODULE, BINARY = (args.pkgdir, args.gendir, args.module,
                                      args.binary)
    reason = _machine_reason()
    tests = [(name, fn) for name, fn in sorted(globals().items())
             if name.startswith('test_') and callable(fn) and
             (args.only is None or args.only in name)]
    failed = passed = 0
    for name, fn in tests:
        if getattr(fn, 'machine', False) and reason:
            print(f'SKIP {name}: {reason}')
            continue
        t0 = time.monotonic()
        try:
            fn()
            passed += 1
            print(f'PASS {name} ({time.monotonic() - t0:.1f} s)')
        except Skip as exc:
            print(f'SKIP {name}: {exc}')
        except Exception:  # pylint: disable=broad-except
            failed += 1
            print(f'FAIL {name}')
            traceback.print_exc()
        sys.stdout.flush()
    if failed:
        return 1
    return 0 if passed else 77


if __name__ == '__main__':
    sys.exit(main())
