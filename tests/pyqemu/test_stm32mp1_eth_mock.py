#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# The helpers of the DK2 Ethernet network stage (D92 A3, qemu:U493;
# tests/pyqemu/stm32mp1_eth_mock.py) without a boot: the
# PYQEMU_ETH_TEST selection, the T1 tap check, the guest snippet and its
# markers, the mock responder's ARP/ICMP/UDP replies, and the stream
# peer over a real Unix socket with QEMU's length framing.  Pure Python,
# no extension, no emulator, no network and no privilege.

import os
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.dont_write_bytecode = True

# pylint: disable=wrong-import-position
import stm32mp1_eth_mock as eth  # noqa: E402

GUEST_MAC = bytes.fromhex('525400d20001')
GUEST = socket.inet_aton(eth.GUEST_IP)
HOST = socket.inet_aton(eth.HOST_IP)


def arp_request(tpa=HOST):
    return eth.ether(eth.BROADCAST, GUEST_MAC, eth.ETH_ARP,
                     eth.arp(1, GUEST_MAC, GUEST, b'\0' * 6, tpa))


def icmp_echo(data=b'ping-data', dst_mac=eth.HOST_MAC):
    icmp = struct.pack('!BBHHH', 8, 0, 0, 0x1234, 1) + data
    icmp = icmp[:2] + struct.pack('!H', eth.checksum(icmp)) + icmp[4:]
    return eth.ether(dst_mac, GUEST_MAC, eth.ETH_IP,
                     eth.ipv4(GUEST, HOST, eth.IP_ICMP, icmp, ident=7))


def udp(data, dport=eth.UDP_ECHO_PORT, sport=40000):
    body = struct.pack('!HHHH', sport, dport, 8 + len(data), 0) + data
    return eth.ether(eth.HOST_MAC, GUEST_MAC, eth.ETH_IP,
                     eth.ipv4(GUEST, HOST, eth.IP_UDP, body))


class Selection(unittest.TestCase):

    def test_eth_mode(self):
        self.assertIsNone(eth.eth_mode({}))
        self.assertIsNone(eth.eth_mode({eth.ETH_ENV: ''}))
        self.assertEqual(eth.eth_mode({eth.ETH_ENV: 'mock'}), 'mock')
        self.assertEqual(eth.eth_mode({eth.ETH_ENV: 'tap'}), 'tap')
        with self.assertRaises(ValueError):
            eth.eth_mode({eth.ETH_ENV: 'slirp'})

    def test_tap_problem(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIn('no interface',
                          eth.tap_problem('tap-x', sysfs=tmp))
            os.mkdir(os.path.join(tmp, 'eth0'))
            self.assertIn('not a tun/tap',
                          eth.tap_problem('eth0', sysfs=tmp))
            tap = os.path.join(tmp, 'tap-x')
            os.mkdir(tap)
            for name, value in (('tun_flags', '0x1002'), ('owner', '-2')):
                with open(os.path.join(tap, name), 'w',
                          encoding='ascii') as fh:
                    fh.write(value + '\n')
            self.assertIn('belongs to uid',
                          eth.tap_problem('tap-x', sysfs=tmp))
            with open(os.path.join(tap, 'owner'), 'w',
                      encoding='ascii') as fh:
                fh.write(f'{os.getuid()}\n')
            self.assertIn('not accessible',
                          eth.tap_problem('tap-x', sysfs=tmp,
                                          tun=os.path.join(tmp, 'none')))
            # a usable tun node; then the address checks
            tun = os.path.join(tmp, 'tun')
            with open(tun, 'w', encoding='ascii'):
                pass

            def problem(addrs):
                return eth.tap_problem('tap-x', sysfs=tmp, tun=tun,
                                       addresses=lambda _i: addrs)
            self.assertIn('cannot read the addresses', problem(None))
            self.assertIn('is not an address of tap-x (has: none)',
                          problem([]))
            # HOST_IP elsewhere on the host does not count
            self.assertIn('(has: 10.0.0.1)', problem(['10.0.0.1']))
            # on the tap but not assigned on this host: the bind fails
            # (it is the tap's address only in this fake)
            with socket.socket() as probe:
                try:
                    probe.bind((eth.HOST_IP, 0))
                    bindable = True
                except OSError:
                    bindable = False
            got = problem([eth.HOST_IP])
            if bindable:
                self.assertIsNone(got)
            else:
                self.assertIn(f'{eth.HOST_IP} is not bindable', got)
        self.assertEqual(eth.tap_setup('tap-y')[0],
                         'sudo ip tuntap add dev tap-y mode tap user $USER')


class Icount(unittest.TestCase):

    def test_icount_arg(self):
        self.assertEqual(eth.icount_arg(None, 'shift=4,sleep=off'),
                         'shift=4,sleep=off')
        self.assertIsNone(eth.icount_arg('none', 'shift=4,sleep=off'))
        self.assertEqual(eth.icount_arg('shift=3', 'x'), 'shift=3')
        for bad in ('', ' ', 4):
            with self.assertRaises(ValueError):
                eth.icount_arg(bad, 'x')

    def test_ipv4_addresses(self):
        # lo has 127.0.0.1 wherever ip(8) exists; None without ip(8)
        got = eth.ipv4_addresses('lo')
        if got is not None:
            self.assertIn('127.0.0.1', got)
        self.assertIn(eth.ipv4_addresses('no-such-if-u493'), (None, []))


class Snippet(unittest.TestCase):

    def test_lines(self):
        for mode in eth.ETH_MODES:
            lines = eth.snippet_lines(mode)
            self.assertEqual(lines[0], f'ETH_MODE={mode}')
            for line in lines:
                self.assertFalse(line.lstrip().startswith('#'), line)
                self.assertTrue(line.strip(), lines)
                # the echo of a typed line never shows a marker
                self.assertEqual(eth.markers(line), set(), line)
                for m in eth.MARKERS:
                    self.assertNotIn(m, line)
            text = '\n'.join(lines)
            self.assertIn(f'ip addr add {eth.GUEST_IP}/{eth.PREFIX}', text)
            self.assertIn(f'ping -c 3 -W 2 {eth.HOST_IP}', text)
            self.assertIn(f"'{eth.HOST_IP}',{eth.UDP_ECHO_PORT}", text)
            self.assertIn(f"'{eth.HOST_IP}',{eth.TCP_ECHO_PORT}", text)
        with self.assertRaises(ValueError):
            eth.snippet_lines('user')

    def test_continuation(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 's.sh')
            with open(path, 'w', encoding='utf-8') as fh:
                fh.write('# c\n\na && \\\nb "x;\\\ny"\n#d\nz\n')
            self.assertEqual(eth.snippet_lines('mock', path),
                             ['ETH_MODE=mock', 'a && b "x;y"', 'z'])
            with open(path, 'a', encoding='utf-8') as fh:
                fh.write('end \\\n')
            with self.assertRaises(ValueError):
                eth.snippet_lines('mock', path)

    def test_shell_syntax(self):
        # the checked-in snippet is valid sh as a file, too
        sh = '/bin/sh'
        if not os.access(sh, os.X_OK):
            self.skipTest('no /bin/sh')
        rc = subprocess.run([sh, '-n', eth.SNIPPET], check=False,
                            timeout=10).returncode
        self.assertEqual(rc, 0)

    def test_markers(self):
        text = ('root@stm32mp1:~# echo "ETH-LINK=$(cat x)"\r\n'
                'ETH-LINK=1\r\nPING 192.0.2.1\r\n'
                'x ETH-PING-OK\r\nETH-UDP-OK\nETH-TCP-BAD\r\n')
        self.assertEqual(eth.markers(text), {'ETH-LINK=1', 'ETH-UDP-OK'})
        self.assertEqual(set(eth.MODE_MARKERS['tap']), set(eth.MARKERS))
        self.assertNotIn('ETH-TCP-OK', eth.MODE_MARKERS['mock'])


class Frames(unittest.TestCase):

    def test_checksum(self):
        # RFC 1071 example
        data = bytes.fromhex('0001f203f4f5f6f7')
        self.assertEqual(eth.checksum(data), ~0xddf2 & 0xffff)
        hdr = eth.ipv4(GUEST, HOST, eth.IP_UDP, b'')[:20]
        self.assertEqual(eth.checksum(hdr), 0)

    def test_arp(self):
        r = eth.Responder()
        out = r.reply(arp_request())
        self.assertEqual(len(out), 1)
        f = out[0]
        self.assertEqual(len(f), 60)
        self.assertEqual(f[:6], GUEST_MAC)
        self.assertEqual(f[6:12], eth.HOST_MAC)
        (_h, _p, _hl, _pl, op, sha, spa, tha, tpa) = struct.unpack(
            '!HHBBH6s4s6s4s', f[14:42])
        self.assertEqual((op, sha, spa, tha, tpa),
                         (2, eth.HOST_MAC, HOST, GUEST_MAC, GUEST))
        # another address, a reply, a short frame: no answer
        self.assertEqual(r.reply(arp_request(socket.inet_aton('192.0.2.9'))),
                         [])
        self.assertEqual(r.reply(f), [])
        self.assertEqual(r.reply(b'\0' * 10), [])
        self.assertEqual(r.counts['replies'], 1)

    def test_icmp(self):
        r = eth.Responder()
        out = r.reply(icmp_echo(b'abc'))
        self.assertEqual(len(out), 1)
        f = out[0]
        ip = f[14:]
        self.assertEqual(eth.checksum(ip[:20]), 0)
        self.assertEqual((ip[9], ip[12:16], ip[16:20]),
                         (eth.IP_ICMP, HOST, GUEST))
        icmp = ip[20:struct.unpack('!H', ip[2:4])[0]]
        self.assertEqual(icmp[0], 0)
        self.assertEqual(eth.checksum(icmp), 0)
        self.assertEqual(icmp[4:], struct.pack('!HH', 0x1234, 1) + b'abc')
        # not to our MAC: dropped
        self.assertEqual(r.reply(icmp_echo(dst_mac=b'\x02' * 6)), [])
        self.assertEqual(r.counts['icmp'], 1)

    def test_udp(self):
        r = eth.Responder()
        f = r.reply(udp(b'dk2-udp'))[0]
        ip = f[14:]
        body = ip[20:struct.unpack('!H', ip[2:4])[0]]
        self.assertEqual(struct.unpack('!HHHH', body[:8]),
                         (eth.UDP_ECHO_PORT, 40000, 15, 0))
        self.assertEqual(body[8:], b'dk2-udp')
        self.assertEqual(r.reply(udp(b'x', dport=9)), [])
        self.assertEqual(r.counts['udp'], 2)


class Peer(unittest.TestCase):

    def test_stream(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'eth.sock')
            peer = eth.StreamPeer(path)
            try:
                with socket.socket(socket.AF_UNIX) as c:
                    c.connect(path)
                    c.settimeout(10)
                    self.assertTrue(peer.connected.wait(10))
                    # two frames in one write, the second split
                    a, b = arp_request(), udp(b'dk2-udp')
                    data = struct.pack('!I', len(a)) + a + \
                        struct.pack('!I', len(b)) + b
                    c.sendall(data[:70])
                    c.sendall(data[70:])
                    got, buf = [], b''
                    while len(got) < 2:
                        buf += c.recv(4096)
                        while len(buf) >= 4 and \
                                len(buf) >= 4 + struct.unpack(
                                    '!I', buf[:4])[0]:
                            n = struct.unpack('!I', buf[:4])[0]
                            got.append(buf[4:4 + n])
                            buf = buf[4 + n:]
                self.assertEqual(struct.unpack('!H', got[0][12:14])[0],
                                 eth.ETH_ARP)
                self.assertTrue(got[1].rstrip(b'\0').endswith(b'dk2-udp'))
                self.assertEqual(peer.counts['replies'], 2)
            finally:
                peer.close()
            self.assertFalse(os.path.exists(path))
            self.assertIsNone(peer.error)

    def test_close_without_client(self):
        with tempfile.TemporaryDirectory() as tmp:
            peer = eth.StreamPeer(os.path.join(tmp, 'eth.sock'))
            peer.close()
            self.assertFalse(peer.alive)
            self.assertIsNone(peer.error)

    def test_close_races_accept(self):
        # close() first marks the peer closed, then the accept returns:
        # the thread must drop the late connection and exit
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'eth.sock')
            peer = eth.StreamPeer(path)
            # pylint: disable=protected-access
            with peer._state:
                peer._closed = True
                with socket.socket(socket.AF_UNIX) as c:
                    c.connect(path)
                    c.settimeout(10)
                    # the thread accepted and blocks on _state; release
                    # it, then it must close the connection (EOF here)
                    peer._state.release()
                    try:
                        self.assertEqual(c.recv(16), b'')
                    finally:
                        peer._state.acquire()
            peer.close()
            self.assertFalse(peer.alive)
            self.assertFalse(peer.connected.is_set())
            self.assertIsNone(peer.error)


class Echo(unittest.TestCase):

    def test_host_echo_localhost(self):
        errors = []
        old = threading.excepthook
        threading.excepthook = errors.append
        try:
            host = eth.HostEcho('127.0.0.1', 0, 0)
            try:
                with socket.create_connection(('127.0.0.1', host.tcp_port),
                                              10) as c:
                    c.sendall(b'dk2-tcp')
                    self.assertEqual(c.recv(64), b'dk2-tcp')
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as u:
                    u.settimeout(10)
                    u.sendto(b'dk2-udp', ('127.0.0.1', host.udp_port))
                    self.assertEqual(u.recv(64), b'dk2-udp')
                self.assertEqual(host.served, 2)
            finally:
                host.close()
            self.assertFalse(host.alive)
            self.assertEqual(host.errors, [])
        finally:
            threading.excepthook = old
        self.assertEqual(errors, [])

    def test_host_echo_close_idle(self):
        host = eth.HostEcho('127.0.0.1', 0, 0)
        host.close()
        self.assertFalse(host.alive)
        self.assertEqual(host.errors, [])


AUTO = 'stm32mp1 login: root (automatic login)\r\n\r\n'
SHELL = 'root@stm32mp1:~# '


class LoginSteps(unittest.TestCase):

    def test_autologin(self):
        lg = eth.Login(5)
        text = 'xxxxx' + AUTO
        self.assertEqual(lg.step(text, 0), ('wait', None))
        self.assertEqual(lg.step(text, 100), ('wait', None))
        text += SHELL
        self.assertEqual(lg.step(text, 101), ('shell', len(text)))
        self.assertEqual((lg.typed, lg.autologins), (set(), 1))

    def test_timeout_then_getty_restart(self):
        # runs 8 and 9: the first automatic login timed out, the
        # restarted getty logged in again; nothing is typed
        lg = eth.Login()
        text = AUTO + 'Login timed out after 60 seconds.\r\n'
        self.assertEqual(lg.step(text, 0), ('wait', None))
        text += 'ST OpenSTLinux\r\n\r\nstm32mp1 login: '
        # a fresh prompt whose automatic-login text is still coming
        self.assertEqual(lg.step(text, 1), ('wait', None))
        text += 'root (aut'
        self.assertEqual(lg.step(text, 50), ('wait', None))
        text += 'omatic login)\r\n' + SHELL
        self.assertEqual(lg.step(text, 51)[0], 'shell')
        self.assertEqual((lg.typed, lg.timeouts, lg.autologins),
                         (set(), 1, 2))

    def test_bare_prompt_typed_once(self):
        lg = eth.Login(settle=10)
        text = 'stm32mp1 login: '
        self.assertEqual(lg.step(text, 0), ('wait', None))
        self.assertEqual(lg.step(text, 5), ('wait', None))
        self.assertEqual(lg.step(text, 10), ('type', None))
        text += 'root\r\n'
        self.assertEqual(lg.step(text, 11), ('wait', None))
        self.assertEqual(lg.step(text, 100), ('wait', None))
        # a new bare prompt (e.g. after a failed login) is typed at once
        text += 'Login incorrect\r\nstm32mp1 login: '
        self.assertEqual(lg.step(text, 101), ('wait', None))
        self.assertEqual(lg.step(text, 111), ('type', None))
        self.assertEqual(len(lg.typed), 2)


EXTLINUX = """# Generic Distro Configuration file generated by OpenEmbedded
menu title Select the boot mode
MENU BACKGROUND /splash_portrait.bmp
TIMEOUT 20
DEFAULT OpenSTLinux
LABEL OpenSTLinux
\tKERNEL /uImage
\tFDTDIR /
\tINITRD /st-image-resize-initrd
\tAPPEND root=PARTUUID=e91c4e10-16e6-4c0e-bd0e-77becf4a3582 rootwait \
rw   earlycon console=${console},${baudrate}
LABEL stm32mp157c-dk2-a7-examples
\tKERNEL /uImage
\tFDT /stm32mp157c-dk2-a7-examples.dtb
\tINITRD /st-image-resize-initrd
\tAPPEND root=PARTUUID=e91c4e10-16e6-4c0e-bd0e-77becf4a3582 rootwait rw
"""


class Extlinux(unittest.TestCase):

    def test_pinned_entry(self):
        # the pinned bootfs file, its OpenSTLinux APPEND rejoined (the
        # literal is split only to fit the line length)
        text = EXTLINUX.replace('rootwait \\\n', 'rootwait ')
        entry = eth.parse_extlinux(text)
        self.assertEqual(entry['label'], 'OpenSTLinux')
        self.assertEqual(entry['initrd'], '/st-image-resize-initrd')
        self.assertEqual(eth.uboot_boot_cmd(entry, eth.EXTLINUX_DTB),
                         eth.UBOOT_BOOT_NO_RESIZE)
        # U507 (D95 C6 U-a): the UART7 fdt edit after the DTB load
        self.assertEqual(eth.uboot_boot_cmd(entry, eth.EXTLINUX_DTB,
                                            fdt_cmds=eth.UBOOT_FDT_UART7),
                         eth.UBOOT_BOOT_UART7)
        self.assertEqual(eth.UBOOT_BOOT_UART7.replace(
            '; '.join(eth.UBOOT_FDT_UART7) + '; ', ''),
            eth.UBOOT_BOOT_NO_RESIZE)
        cmds = eth.UBOOT_BOOT_UART7.split('; ')
        self.assertLess(cmds.index('load mmc 0:8 ${fdt_addr_r} '
                                   '/stm32mp157c-dk2.dtb'),
                        cmds.index('fdt addr ${fdt_addr_r}'))
        self.assertEqual(cmds[-1], 'bootm ${kernel_addr_r} - ${fdt_addr_r}')
        for bad in ('fdt resize', ['fdt resize; reset'], [''], [3]):
            with self.assertRaises(ValueError):
                eth.uboot_boot_cmd(entry, eth.EXTLINUX_DTB, fdt_cmds=bad)
        a7 = eth.parse_extlinux(text, 'stm32mp157c-dk2-a7-examples')
        self.assertIn('${fdt_addr_r} /stm32mp157c-dk2-a7-examples.dtb;',
                      eth.uboot_boot_cmd(a7, eth.EXTLINUX_DTB))
        with self.assertRaises(ValueError):
            eth.parse_extlinux(text, 'none')
        with self.assertRaises(ValueError):
            eth.uboot_boot_cmd({'label': 'x', 'kernel': '/k'}, 'd.dtb')
        with self.assertRaises(ValueError):
            eth.uboot_boot_cmd({'label': 'x', 'kernel': '/k',
                                'append': 'a'}, 'd.dtb')


if __name__ == '__main__':
    unittest.main()
