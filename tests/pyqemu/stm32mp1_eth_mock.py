#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# The host side of the STM32MP157C-DK2 Ethernet network stage of the
# opt-in OpenSTLinux boot test (D92 A3, qemu:U493): the stage selection
# (PYQEMU_ETH_TEST=mock|tap), the checked-in guest shell snippet
# (data/stm32mp1_eth_guest.sh), the console markers, and the mock peer:
# a tiny Ethernet responder for the "mock" topology (D92 Q8) that
# answers ARP for its address, ICMP echo and UDP echo (port 5555), on a
# QEMU ``-netdev stream`` Unix socket (QEMU's framing: a 4-byte
# big-endian length, then the frame).  TCP needs a host stack, so TCP
# runs only in the tap topology (T1).  Standard library only; no
# extension, no emulator: tests/pyqemu/test_stm32mp1_eth_mock.py checks
# it without a boot.

import os
import re
import socket
import struct
import subprocess
import threading

#: the stage selector and its values (unset or empty: no network stage)
ETH_ENV = 'PYQEMU_ETH_TEST'
ETH_MODES = ('mock', 'tap')
#: the tap of the T1 topology (pre-created by root, see TAP_SETUP)
TAP_ENV = 'PYQEMU_ETH_TAP'
TAP_DEFAULT = 'tap-dk2'
#: the guest and host addresses (RFC 5737 TEST-NET-1)
GUEST_IP = '192.0.2.2'
HOST_IP = '192.0.2.1'
PREFIX = 24
#: the mock peer's MAC (locally administered)
HOST_MAC = bytes.fromhex('525400d200fe')
#: the UDP echo port (mock peer and tap host) and the TCP echo port (tap
#: host); unprivileged ports, as the T1 host side runs as the user
UDP_ECHO_PORT = 5555
TCP_ECHO_PORT = 5555
#: the guest snippet, typed line by line on the console after login
SNIPPET = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                       'data', 'stm32mp1_eth_guest.sh')
#: the snippet's markers, each alone on its console line; the snippet
#: never types one literally (its echo must not match)
MARKERS = ('ETH-LINK=1', 'ETH-PING-OK', 'ETH-UDP-OK', 'ETH-TCP-OK')
MODE_MARKERS = {'mock': MARKERS[:3], 'tap': MARKERS}

#: the one-time root setup of T1, printed when the tap is unusable
TAP_SETUP = (
    'sudo ip tuntap add dev {tap} mode tap user $USER',
    'sudo ip addr add 192.0.2.1/24 dev {tap}',
    'sudo ip link set {tap} up',
)

ETH_ARP, ETH_IP = 0x0806, 0x0800
IP_ICMP, IP_UDP = 1, 17
BROADCAST = b'\xff' * 6


def eth_mode(env=None):
    """
    The network stage of ``env`` (default os.environ): None when
    PYQEMU_ETH_TEST is unset or empty, else 'mock' or 'tap'.
    ValueError for another value (a typo must not skip silently).
    """
    value = (os.environ if env is None else env).get(ETH_ENV, '')
    if not value:
        return None
    if value not in ETH_MODES:
        raise ValueError(f'{ETH_ENV}={value!r}: expected one of '
                         f'{", ".join(ETH_MODES)} or unset')
    return value


def ipv4_addresses(ifname):
    """
    The IPv4 addresses of interface ``ifname`` (``ip -o -4 addr show
    dev``, iproute2; no privilege), an empty list when it has none, or
    None when they cannot be read (no ``ip``, an error).
    """
    try:
        out = subprocess.run(['ip', '-o', '-4', 'addr', 'show', 'dev',
                              ifname], check=True, capture_output=True,
                             text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return re.findall(r'\binet (\d+\.\d+\.\d+\.\d+)/', out)


def tap_problem(tap, *, sysfs='/sys/class/net', tun='/dev/net/tun',
                addresses=ipv4_addresses):
    """
    Why the T1 tap ``tap`` cannot be used unprivileged, or None: it
    must exist, belong to this user (or to nobody), /dev/net/tun must be
    readable and writable, HOST_IP must be one of the tap's own IPv4
    addresses (``addresses(tap)``, `ipv4_addresses`; an address on
    another interface does not count) and bindable.
    """
    base = os.path.join(sysfs, tap)
    if not os.path.isdir(base):
        return f'no interface {tap}'
    try:
        with open(os.path.join(base, 'tun_flags'), encoding='ascii'):
            pass
        with open(os.path.join(base, 'owner'), encoding='ascii') as fh:
            owner = int(fh.read().strip())
    except (OSError, ValueError):
        return f'{tap} is not a tun/tap device'
    if owner not in (-1, os.getuid()):
        return f'{tap} belongs to uid {owner}'
    if not os.access(tun, os.R_OK | os.W_OK):
        return f'{tun} is not accessible'
    addrs = addresses(tap)
    if addrs is None:
        return f'cannot read the addresses of {tap} (ip -4 addr)'
    if HOST_IP not in addrs:
        return f'{HOST_IP} is not an address of {tap} (has: ' \
            f'{", ".join(addrs) or "none"})'
    try:
        with socket.socket() as s:
            s.bind((HOST_IP, 0))
    except OSError as e:
        return f'{HOST_IP} is not bindable ({e})'
    return None


def icount_arg(value, default):
    """
    The ``-icount`` argument of a boot for ``value`` (a CLI or
    environment value): None -> ``default``; ``'none'`` -> None (no
    icount, the host-paced virtual clock); another non-empty str as
    is.  ValueError for an empty or non-str value.
    """
    if value is None:
        return default
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'icount: expected an -icount argument or '
                         f'"none", got {value!r}')
    return None if value == 'none' else value


def tap_setup(tap):
    """The T1 root setup commands for ``tap``."""
    return [c.format(tap=tap) for c in TAP_SETUP]


def snippet_lines(mode, path=SNIPPET):
    """
    The guest snippet's command lines for ``mode``: the file without
    comments and blank lines, a line ending in a backslash joined with
    the next (the backslash-newline removed, as the shell does), after
    an ``ETH_MODE=<mode>`` line.  ValueError for an unknown mode or a
    continuation at the end of the file.
    """
    if mode not in ETH_MODES:
        raise ValueError(f'unknown mode {mode!r}')
    out = [f'ETH_MODE={mode}']
    pending = None
    with open(path, encoding='utf-8') as fh:
        for line in fh:
            line = line.rstrip('\n')
            if pending is None and \
                    (not line.strip() or line.lstrip().startswith('#')):
                continue
            line = line if pending is None else pending + line
            if line.endswith('\\'):
                pending = line[:-1]
                continue
            pending = None
            out.append(line)
    if pending is not None:
        raise ValueError(f'{path}: a continuation at the end of the file')
    return out


def markers(text):
    """The set of MARKERS that stand alone on a line of ``text``."""
    found = set()
    for m in MARKERS:
        if re.search(r'^' + re.escape(m) + r'\r?$', text, re.M):
            found.add(m)
    return found


#: the serial console's login (the pinned image auto-logs in root on
#: ttySTM0; agetty writes "login: " and then "root (automatic login)").
#: ``login`` gives up after 60 s of *guest* time ("Login timed out after
#: 60 seconds.", seen in U493 runs 8 and 9) and systemd restarts the
#: getty, which auto-logs in again.
SHELL_PROMPT = re.compile(r'root@[^\n]*# ')
LOGIN_PROMPT = re.compile(r'login: ')
AUTOLOGIN = 'root (automatic login)'
LOGIN_TIMEOUT = 'Login timed out'
#: host seconds a bare "login: " must stay bare before the harness types
#: the user name (agetty may write the autologin text a bit later)
LOGIN_SETTLE = 10.0


class Login:
    """
    The console login state machine of the network stage, fed with the
    console text (no I/O): ``step(text, now)`` returns ``('shell', end)``
    once a root shell prompt follows the start offset, ``('type',
    None)`` when the caller should type ``root`` now (a bare login prompt
    that stayed bare for LOGIN_SETTLE seconds and was not typed at yet),
    else ``('wait', None)``: an automatic login in progress, a login
    timeout (the getty restarts), or a prompt still settling.  Each
    prompt is typed at once at most.
    """

    def __init__(self, start=0, settle=LOGIN_SETTLE):
        self.start = start
        self.settle = settle
        self.typed = set()
        self.seen = {}
        self.timeouts = 0
        self.autologins = 0

    def step(self, text, now):
        """One poll; see the class."""
        prompts = list(LOGIN_PROMPT.finditer(text, self.start))
        self.autologins = sum(
            1 for p in prompts if text.startswith(AUTOLOGIN, p.end()))
        self.timeouts = text.count(LOGIN_TIMEOUT, self.start)
        m = SHELL_PROMPT.search(text, self.start)
        if m:
            return 'shell', m.end()
        if not prompts:
            return 'wait', None
        last = prompts[-1]
        rest = text[last.end():]
        partial = rest.strip() and AUTOLOGIN.startswith(rest.strip())
        if rest.startswith(AUTOLOGIN) or partial or \
                LOGIN_TIMEOUT in rest or last.start() in self.typed:
            return 'wait', None
        first = self.seen.setdefault(last.start(), now)
        if now - first < self.settle:
            return 'wait', None
        self.typed.add(last.start())
        return 'type', None


def parse_extlinux(text, label=None):
    """
    The entry ``label`` (default: the DEFAULT one, else the first) of an
    extlinux.conf ``text``: a dict with the ``kernel``, ``fdt`` (FDT),
    ``fdtdir`` (FDTDIR), ``initrd`` and ``append`` values present.
    ValueError when there is no such entry.
    """
    default, entries, cur = None, {}, None
    for line in text.splitlines():
        words = line.strip().split(None, 1)
        if not words or words[0].startswith('#'):
            continue
        key = words[0].upper()
        value = words[1].strip() if len(words) > 1 else ''
        if key == 'DEFAULT':
            default = value
        elif key == 'LABEL':
            cur = entries.setdefault(value, {'label': value})
        elif cur is not None and key in ('KERNEL', 'LINUX', 'FDT',
                                         'DEVICETREE', 'FDTDIR', 'INITRD',
                                         'APPEND'):
            key = {'LINUX': 'kernel', 'DEVICETREE': 'fdt'}.get(
                key, key.lower())
            cur[key] = value
    want = label or default or next(iter(entries), None)
    if want not in entries:
        raise ValueError(f'extlinux: no entry {want!r}')
    return entries[want]


def uboot_boot_cmd(entry, dtb, dev='mmc 0:8', fdt_cmds=()):
    """
    The U-Boot command that boots the extlinux ``entry`` (`parse_extlinux`)
    from ``dev`` without its INITRD: load the kernel and the DTB (the
    entry's FDT, else ``dtb`` in its FDTDIR), run ``fdt_cmds`` (U-Boot
    commands that edit the loaded DTB, e.g. `UBOOT_FDT_UART7`; none by
    default), set bootargs to its APPEND and ``bootm`` (a legacy
    uImage).  ValueError without a kernel, a DTB or an APPEND, or for an
    ``fdt_cmds`` entry that is not a str or holds a ``;``.
    """
    if isinstance(fdt_cmds, str):
        raise ValueError('fdt_cmds is a sequence of commands')
    for cmd in fdt_cmds:
        if not isinstance(cmd, str) or ';' in cmd or not cmd.strip():
            raise ValueError(f'fdt_cmds: {cmd!r} is not one command')
    for key in ('kernel', 'append'):
        if key not in entry:
            raise ValueError(f'extlinux entry {entry.get("label")!r} has '
                             f'no {key.upper()}')
    fdt = entry.get('fdt')
    if fdt is None:
        if 'fdtdir' not in entry:
            raise ValueError(f'extlinux entry {entry.get("label")!r} has '
                             f'no FDT or FDTDIR')
        fdt = entry['fdtdir'].rstrip('/') + '/' + dtb
    append = ' '.join(entry['append'].split())
    return (f'load {dev} ${{kernel_addr_r}} {entry["kernel"]}; '
            f'load {dev} ${{fdt_addr_r}} {fdt}; '
            + ''.join(f'{cmd}; ' for cmd in fdt_cmds) +
            f'setenv bootargs {append}; '
            f'bootm ${{kernel_addr_r}} - ${{fdt_addr_r}}')


#: the DK2 network stage's boot without the first-boot resize initrd,
#: as `uboot_boot_cmd` makes it from the pinned bootfs member
#: (catalogue role ``bootfs``, sha256 eb0e4ece...) file
#: /mmc0_extlinux/stm32mp157c-dk2_extlinux.conf, label OpenSTLinux.  The
#: test derives it from the cached member with debugfs when it can and
#: falls back to this copy (test_stm32mp1_eth_mock checks they agree);
#: the bootfs is partition 8 of the generated card (the pinned TSV).
EXTLINUX_PATH = '/mmc0_extlinux/stm32mp157c-dk2_extlinux.conf'
EXTLINUX_DTB = 'stm32mp157c-dk2.dtb'
UBOOT_BOOT_NO_RESIZE = (
    'load mmc 0:8 ${kernel_addr_r} /uImage; '
    'load mmc 0:8 ${fdt_addr_r} /stm32mp157c-dk2.dtb; '
    'setenv bootargs root=PARTUUID=e91c4e10-16e6-4c0e-bd0e-77becf4a3582 '
    'rootwait rw earlycon console=${console},${baudrate}; '
    'bootm ${kernel_addr_r} - ${fdt_addr_r}')
#: the U-Boot commands that enable the DK2's UART7 (``/dev/ttySTM2``,
#: disabled in the pinned DTB) in the loaded DTB before ``bootm``
#: (qemu:D95 C6 U-a, U507; cortex-m0-uart-link.md section 6): the pinned
#: U-Boot (catalogue role ``uboot``, sha256 15ef4e3e...) has the ``fdt``
#: command (the strings of the binary: its help "flattened device tree
#: utility commands", the ``fdt resize``/``fdt set`` usage lines, and
#: ``fdt addr -q ${fdt_addr_r}`` in its built-in environment); the node
#: path and its ``status = "disabled"`` are the pinned DTB's (role
#: ``dtb``, sha256 b46c35a8...)
UBOOT_FDT_UART7 = (
    'fdt addr ${fdt_addr_r}',
    'fdt resize',
    'fdt set /soc/bus@5c007000/serial@40018000 status okay')
#: `UBOOT_BOOT_NO_RESIZE` with `UBOOT_FDT_UART7` after the DTB load, as
#: `uboot_boot_cmd` makes it with ``fdt_cmds=UBOOT_FDT_UART7`` (the M0
#: UART Linux stage's boot, U509; test_stm32mp1_eth_mock checks they
#: agree)
UBOOT_BOOT_UART7 = (
    'load mmc 0:8 ${kernel_addr_r} /uImage; '
    'load mmc 0:8 ${fdt_addr_r} /stm32mp157c-dk2.dtb; '
    'fdt addr ${fdt_addr_r}; fdt resize; '
    'fdt set /soc/bus@5c007000/serial@40018000 status okay; '
    'setenv bootargs root=PARTUUID=e91c4e10-16e6-4c0e-bd0e-77becf4a3582 '
    'rootwait rw earlycon console=${console},${baudrate}; '
    'bootm ${kernel_addr_r} - ${fdt_addr_r}')


def checksum(data):
    """The Internet checksum of ``data``."""
    if len(data) % 2:
        data += b'\0'
    s = sum(struct.unpack(f'!{len(data) // 2}H', data))
    while s >> 16:
        s = (s & 0xffff) + (s >> 16)
    return ~s & 0xffff


def ipv4(src, dst, proto, payload, ident=0):
    """An IPv4 packet (no options, TTL 64) around ``payload``."""
    hdr = struct.pack('!BBHHHBBH4s4s', 0x45, 0, 20 + len(payload), ident,
                      0, 64, proto, 0, src, dst)
    hdr = hdr[:10] + struct.pack('!H', checksum(hdr)) + hdr[12:]
    return hdr + payload


def ether(dst, src, ethertype, payload):
    """An Ethernet II frame, padded to the 60-byte minimum."""
    frame = dst + src + struct.pack('!H', ethertype) + payload
    return frame + b'\0' * max(0, 60 - len(frame))


def arp(op, sha, spa, tha, tpa):
    """An Ethernet/IPv4 ARP payload."""
    return struct.pack('!HHBBH6s4s6s4s', 1, ETH_IP, 6, 4, op,
                       sha, spa, tha, tpa)


class Responder:
    """
    The mock peer's frame logic: ``reply(frame)`` is the list of frames
    it answers ``frame`` with.  ``counts`` counts the frames seen by
    kind (arp, icmp, udp, other) and the replies sent.
    """

    def __init__(self, ip=HOST_IP, mac=HOST_MAC, udp_port=UDP_ECHO_PORT):
        self.ip = socket.inet_aton(ip)
        self.mac = mac
        self.udp_port = udp_port
        self.counts = {'arp': 0, 'icmp': 0, 'udp': 0, 'other': 0,
                       'replies': 0}

    def reply(self, frame):
        """The reply frames to ``frame`` (bytes), possibly none."""
        out = self._reply(bytes(frame))
        self.counts['replies'] += len(out)
        return out

    def _reply(self, frame):
        if len(frame) < 14:
            self.counts['other'] += 1
            return []
        dst, src = frame[:6], frame[6:12]
        (etype,) = struct.unpack('!H', frame[12:14])
        if dst not in (self.mac, BROADCAST):
            self.counts['other'] += 1
            return []
        if etype == ETH_ARP and len(frame) >= 42:
            self.counts['arp'] += 1
            (_ht, pt, _hl, _pl, op, sha, spa, _tha, tpa) = struct.unpack(
                '!HHBBH6s4s6s4s', frame[14:42])
            if op != 1 or pt != ETH_IP or tpa != self.ip:
                return []
            return [ether(src, self.mac, ETH_ARP,
                          arp(2, self.mac, self.ip, sha, spa))]
        if etype != ETH_IP or len(frame) < 34 or dst != self.mac:
            self.counts['other'] += 1
            return []
        ip = frame[14:]
        ihl = (ip[0] & 0xf) * 4
        (total,) = struct.unpack('!H', ip[2:4])
        proto, saddr, daddr = ip[9], ip[12:16], ip[16:20]
        if ip[0] >> 4 != 4 or daddr != self.ip or total > len(ip) or \
                struct.unpack('!H', ip[6:8])[0] & 0x3fff:
            self.counts['other'] += 1
            return []
        body = ip[ihl:total]
        if proto == IP_ICMP and len(body) >= 8 and body[0] == 8:
            self.counts['icmp'] += 1
            icmp = b'\0\0\0\0' + body[4:]
            icmp = icmp[:2] + struct.pack('!H', checksum(icmp)) + icmp[4:]
            return [ether(src, self.mac, ETH_IP,
                          ipv4(self.ip, saddr, IP_ICMP, icmp))]
        if proto == IP_UDP and len(body) >= 8:
            self.counts['udp'] += 1
            sport, dport = struct.unpack('!HH', body[:4])
            if dport != self.udp_port:
                return []
            data = body[8:]
            # checksum 0: none (IPv4)
            udp = struct.pack('!HHHH', dport, sport, 8 + len(data), 0) + data
            return [ether(src, self.mac, ETH_IP,
                          ipv4(self.ip, saddr, IP_UDP, udp))]
        self.counts['other'] += 1
        return []


class StreamPeer:
    """
    The mock peer on a Unix stream socket at ``path``, for a QEMU
    ``-netdev stream,addr.type=unix,addr.path=<path>`` client: a
    daemon thread accepts one connection and answers each frame with
    `Responder.reply`.  ``close()`` stops it (whether or not a client
    connected, and also when the accept races with it) and removes the
    socket; ``alive`` tells whether the thread still runs.
    """

    def __init__(self, path, responder=None):
        self.path = path
        self.responder = responder or Responder()
        self.connected = threading.Event()
        self.error = None
        self._lock = threading.Lock()     # the responder's counts
        self._state = threading.Lock()    # _conn and _closed
        self._closed = False
        self._listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._listener.bind(path)
        self._listener.listen(1)
        self._conn = None
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name='eth-mock-peer')
        self._thread.start()

    @property
    def counts(self):
        """A copy of the responder's counts."""
        with self._lock:
            return dict(self.responder.counts)

    @property
    def alive(self):
        """Whether the peer thread still runs."""
        return self._thread.is_alive()

    def _run(self):
        try:
            conn, _ = self._listener.accept()
        except OSError:
            return
        with self._state:
            if self._closed:
                # close() ran between accept() and here: it did not see
                # this connection, so drop it here
                conn.close()
                return
            self._conn = conn
        self.connected.set()
        buf = b''
        try:
            while True:
                data = conn.recv(65536)
                if not data:
                    return
                buf += data
                while len(buf) >= 4:
                    (n,) = struct.unpack('!I', buf[:4])
                    if len(buf) < 4 + n:
                        break
                    frame, buf = buf[4:4 + n], buf[4 + n:]
                    with self._lock:
                        out = self.responder.reply(frame)
                    for r in out:
                        conn.sendall(struct.pack('!I', len(r)) + r)
        except OSError as e:
            with self._state:
                if not self._closed:
                    self.error = e

    def close(self):
        """Stop the thread and remove the socket file."""
        with self._state:
            self._closed = True
            conn = self._conn
        for s in (conn, self._listener):
            if s is not None:
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
        self._thread.join(5)
        for s in (conn, self._listener):
            if s is not None:
                s.close()
        try:
            os.unlink(self.path)
        except OSError:
            pass


class HostEcho:
    """
    The T1 host's echo service: TCP on ``host``:``port`` and UDP on
    ``host``:``udp_port`` (default HOST_IP, TCP_ECHO_PORT,
    UDP_ECHO_PORT; 0 picks a free port, see ``tcp_port``/``udp_port``),
    in daemon threads; ``served`` counts the echoes (before each is
    sent, so a client that got its echo sees it counted) and ``errors`` the
    unexpected exceptions of the threads.  ``close()`` stops both.
    """

    def __init__(self, host=HOST_IP, port=TCP_ECHO_PORT,
                 udp_port=UDP_ECHO_PORT):
        self._closed = threading.Event()
        self._sock = socket.create_server((host, port))
        self._udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            self._udp.bind((host, udp_port))
        except OSError:
            self._sock.close()
            self._udp.close()
            raise
        self.tcp_port = self._sock.getsockname()[1]
        self.udp_port = self._udp.getsockname()[1]
        self.served = 0
        self.errors = []
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name='eth-tcp-echo')
        self._thread.start()
        self._uthread = threading.Thread(target=self._run_udp, daemon=True,
                                         name='eth-udp-echo')
        self._uthread.start()

    @property
    def alive(self):
        """Whether either echo thread still runs."""
        return self._thread.is_alive() or self._uthread.is_alive()

    def _run_udp(self):
        while not self._closed.is_set():
            try:
                data, addr = self._udp.recvfrom(4096)
            except OSError:
                return
            # after shutdown() recvfrom returns (b'', None)
            if self._closed.is_set() or addr is None:
                return
            try:
                self.served += 1
                self._udp.sendto(data, addr)
            except OSError as e:
                if self._closed.is_set():
                    return
                self.errors.append(e)

    def _run(self):
        while not self._closed.is_set():
            try:
                conn, _ = self._sock.accept()
            except OSError:
                return
            with conn:
                conn.settimeout(30)
                try:
                    data = conn.recv(4096)
                    if data:
                        self.served += 1
                        conn.sendall(data)
                except OSError as e:
                    if not self._closed.is_set():
                        self.errors.append(e)

    def close(self):
        """Stop listening and join the threads."""
        self._closed.set()
        for s in (self._sock, self._udp):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        self._thread.join(5)
        self._uthread.join(5)
        self._sock.close()
        self._udp.close()
