#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# The STM32MP157C-DK2 full boot of the pinned OpenSTLinux SD chain, stage
# S1 (U375/U460; D87): a spawned DK2 (`stm32mp157c_dk2:build`, two CPUs)
# with the console UART4 to a file, the generated OP-TEE SD card as a
# fresh-run snapshot, and the pinned TF-A BL2 FSBL handed over through
# the board's mask-ROM target ('rom', format 'stm32-v1', the DK2 SD
# BOOT_CONTEXT).  The test waits for BL2's board banner ("Model:
# STMicroelectronics STM32MP157C-DK2 ...") and its "Bootrom
# authentication succeeded" line on the console (S1), then (S3,
# qemu:U469) for the STPMIC1 version, the SDMMC1 boot device, the
# DDR size BL2 logs once stm32mp1_ddr_init has passed (the DDR PHY
# ZQ0SR0.ZDONE ready value), BL2's "Booting BL32" handoff and OP-TEE's
# early console line, then (S4, qemu:U472) OP-TEE's primary CPU init
# past the TZC-400 probe (byte reads of its component ID) and the
# HSI/CSI calibration on TIM15 (the RCC's tim15_k/hsi_ck/csi_ck clocks,
# D88) to its normal-world handoff, and U-Boot's banner and DRAM line.
# Since D89 (U472) the USER button reads released, so U-Boot does not
# enter STM32CubeProgrammer download mode, and a guest reset reloads
# the mask-ROM handoff.  Manual runs (U472) with this timebase reach
# U-Boot's autoboot, the kernel ("Starting kernel ...", "Booting Linux
# on physical CPU 0x0"); since D90 removed the false ETZPC DECPROT 6
# GPIOZ gate (GPIOZ is secured by its own SECCFGR) Linux registers the
# GPIOZ bank and runs /init; since U481 modelled LPTIM4 (the tick
# broadcast clockevent of the CPU idle state, whose SVD stub never
# raised its interrupt: CPU1 then waited for a broadcast tick forever,
# an rcu_preempt stall from ~161 s guest time) it reaches the serial
# login prompt at ~320 s guest time (about 25 minutes of host time on a
# non-sanitizer build, --until 'login:').  On this ASan/UBSan build
# Linux takes far longer, so the test
# asserts up to U-Boot's DRAM line and that U-Boot does not see the
# USER button pressed.  Later stages extend the expected lines.
#
# Timebase (U469, U472, user choices, test-only): the machine runs
# under `ICOUNT` (``-icount shift=4,sleep=off``, so round-robin
# single-thread TCG): the guest clock counts 16 ns per instruction, not
# host time.  BL2's SDMMC FIFO read loop has a 2 s timeout, and on an
# ASan/UBSan debug build each MMIO access costs tens of microseconds
# of host time (an I/O recompile and longjmp per access), so under the
# host clock the FIP read timed out.  With shift=0 U-Boot's 1 s
# autoboot countdown (udelay polling CNTPCT) advanced the guest clock
# by about 0.6 ms per host second, so it never finished in a test's
# time; shift=4 (U472, option A) gets through it (shift=3 too, more
# slowly).  The default product timebase is unchanged.
#
# Opt-in: it runs only with PYQEMU_OSTL_TEST=1, the pinned STM32MP157
# SVD and the pinned OpenSTLinux members in the user input cache (no
# fetch), and the built ROM stub (<build>/pyqemu/machines/
# stm32mp1_rom_stub.bin, built by default when llvm-mc/llvm-objcopy are
# found).  The first run generates the SD card image (about 549 MiB of
# qcow2) in the user state's media/ directory; later runs reuse it.
#
# Also a script, for a manual boot with a longer wait or another line:
#
#   PYQEMU_OSTL_TEST=1 <build>/pyvenv/bin/python3 \
#       tests/pyqemu/test_stm32mp1_ostl_boot.py --pkgdir <build>/pyqemu \
#       [--log console.log] [--wait 120] [--until 'BL2: Booting BL32']
#
# (on an ASan/UBSan build, with the environment of
# tests/pyqemu/meson.build).
#
# Network stage (D92 A3, qemu:U493): test_eth_network, run only with
# --eth-stage (meson pyqemu-stm32mp1-ostl-eth-arm-softmmu), skips (77)
# unless PYQEMU_OSTL_TEST=1 and PYQEMU_ETH_TEST=mock|tap.  The console
# is an interactive socket chardev (copied to the log); the NIC is on
# a stream netdev to the in-process mock peer of stm32mp1_eth_mock.py
# (mock: ARP, ICMP echo, UDP echo; no privilege) or on the pre-created
# T1 tap PYQEMU_ETH_TAP (default tap-dk2, host 192.0.2.1/24; tap: the
# host TCP/UDP echo on port 5555 and a host ping of the guest; it skips
# with the one-time root commands when the tap is not usable).  The
# test stops U-Boot's autoboot and pings the host from U-Boot (Q12),
# boots on, logs in and types data/stm32mp1_eth_guest.sh, checking
# its markers.  Timebase: `ETH_ICOUNT` (PYQEMU_ETH_ICOUNT overrides;
# 'none' runs without icount); the Q10 measurement is in
# .agents/knowledge/patterns/stm32mp1-ethernet.md section 10.
# PYQEMU_ETH_LOG keeps the console log.  A manual run:
#
#   PYQEMU_OSTL_TEST=1 <build>/pyvenv/bin/python3 \
#       tests/pyqemu/test_stm32mp1_ostl_boot.py --pkgdir <build>/pyqemu \
#       --log eth.log --eth mock --wait 3000 [--icount shift=4,sleep=on]

import argparse
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback

PKGDIR = os.environ.get('PYQEMU_PKGDIR')
MODULE = os.environ.get('PYQEMU_MODULE', 'qemu._qemu_arm')
TESTS = os.path.dirname(os.path.abspath(__file__))
SRCROOT = os.path.dirname(os.path.dirname(TESTS))
WHEEL = os.path.join(SRCROOT, 'python', 'wheels',
                     'qemu_qmp-0.0.6-py3-none-any.whl')
for p in (WHEEL, os.path.join(SRCROOT, 'python'), SRCROOT, TESTS):
    if p not in sys.path:
        sys.path.insert(0, p)
sys.dont_write_bytecode = True

# pylint: disable=wrong-import-position
import test_media as tm  # noqa: E402
import stm32mp1_eth_mock as eth  # noqa: E402
from pyqemu import catalogue as cat  # noqa: E402
from pyqemu.ir import ProvenanceError  # noqa: E402
from pyqemu.machines import stm32mp1_media as stm  # noqa: E402

SANITIZER_REPORTS = tm.SANITIZER_REPORTS
#: the catalogue role of the pinned TF-A BL2 STM32 image
FSBL_ROLE = 'fsbl'
#: BL2's board banner (S1): the pinned DK2 BL2 DTB's model
MODEL_LINE = 'Model: STMicroelectronics STM32MP157C-DK2 Discovery Board'
#: BL2's CPU banner (TF-A's NOTICE; U-Boot prints its own "CPU:" line
#: without the prefix): once per run of BL2
BL2_CPU_LINE = 'NOTICE:  CPU: STM32MP157C'
#: BL2 logs "succeeded" for any auth_status but 0 or 1, so this line
#: shows the board's BOOT_CONTEXT (D74/G2 0x7CFDD351, D87 D3) reached it
AUTH_LINE = 'Bootrom authentication succeeded'
#: S3 (qemu:U469): BL2 read the STPMIC1 over I2C4, booted from SDMMC1
#: and initialised the DDR (the board's 512 MiB)
PMIC_LINE = 'INFO:    PMIC version = 0x21'
SDMMC_LINES = ('INFO:    Using SDMMC', 'INFO:      Instance 1')
DDR_LINE = 'INFO:    Memory size = 0x20000000 (512 MB)'
#: S3: BL2 loaded the FIP images and hands over to OP-TEE (BL32)
BL32_LINE = 'NOTICE:  BL2: Booting BL32'
#: OP-TEE's early console on the DK2's UART4, its first line
OPTEE_LINE = 'I/TC: Early console on UART#4'
#: S4 (qemu:U472): OP-TEE's primary CPU init got past the TZC-400 probe
#: (stm32mp1_tzc_probe reads the component ID by bytes) and logs its
#: platform DT and ST profile
OPTEE_INIT_LINE = 'I/TC: Primary CPU initializing'
OPTEE_DT_LINE = 'I/TC: Platform stm32mp1: DT stm32mp157c-dk2.dts'
OPTEE_PROFILE_LINE = \
    'I/TC: OP-TEE ST profile: secure_and_system_services'
#: S4 (U472, D88): past the TIM15 HSI/CSI calibration, OP-TEE hands over
#: to the normal world, and U-Boot (BL33) prints its banner and the DDR
OPTEE_NW_LINE = 'I/TC: Primary CPU switching to normal world boot'
UBOOT_LINE = 'U-Boot 2026.04-stm32mp-r1'
UBOOT_DRAM_LINE = 'DRAM:  512 MiB'
#: U472 (D89): U-Boot's download-mode line, absent with the USER button
#: released
UBOOT_DOWNLOAD_LINE = 'STM32Programmer key pressed'
#: the spawned machine's -icount (test-only timebase, module comment);
#: icount requires single-thread TCG
ICOUNT = 'shift=4,sleep=off'
TCG_THREAD = 'single'
#: seconds a spawned build may take (the first one generates the card)
LAUNCH_TIMEOUT = 900
#: seconds to wait for the console line (an ASan/UBSan build is slow)
WAIT = 180
#: seconds to wait for U-Boot's DRAM line (S4: OP-TEE's init and
#: U-Boot's start take minutes more on an ASan/UBSan build)
S4_WAIT = 600
#: the network stage (D92 A3, qemu:U493; PYQEMU_ETH_TEST=mock|tap):
#: U-Boot's autoboot line and prompt, the end of its ping
UBOOT_AUTOBOOT_LINE = 'Hit any key to stop autoboot'
UBOOT_PROMPT = 'STM32MP> '
UBOOT_PING_END = r'is alive|is not alive|No ethernet found|Unknown command'
#: the network stage's -icount (D92 Q10, measured in U493: the boot's
#: own ``shift=4,sleep=off`` gets the U-Boot ping and the Linux ARP,
#: ping and UDP echo against the in-process mock peer, round trips of
#: 1-4 ms guest time; stm32mp1-ethernet.md section 10);
#: PYQEMU_ETH_ICOUNT overrides it, 'none' runs without icount
ETH_ICOUNT = ICOUNT
#: seconds the whole network-stage boot may take (the non-sanitizer
#: login takes about 25-30 minutes of host time)
ETH_WAIT = 3000
#: seconds one snippet line may take, and without console output
ETH_LINE_WAIT = 300
ETH_STALL = 600
#: seconds from the first login prompt to a root shell (a getty restart
#: after "Login timed out" included)
ETH_LOGIN_WAIT = 900
#: the network stage boots from the U-Boot prompt without the
#: first-boot resize initrd (st-image-resize-initrd, which grows the
#: card's partitions on every snapshot run; `no_resize_boot_cmd`).  In
#: U493 the vendor chain hung in the online ext4 resize of the rootfs
#: (~153 s guest time; CPU1 in OP-TEE's PSCI standby, CPU0 in the
#: kernel with IRQs masked) in 6 of 7 boots, also with the netdev
#: removed (the stm32mp1-eth device was present in all of them, and
#: there was no rerun of the pre-U491 tree): not shown to be
#: pre-existing, a relation to U491/U492 or the resize path is open;
#: store debt qemu:U502, stm32mp1-ethernet.md section 10
#: the catalogue role of the pinned bootfs (the extlinux.conf source)
BOOTFS_ROLE = 'bootfs'


def fsbl_path():
    """The pinned FSBL from the user cache (installed from a local
    archive if its slot is empty; no fetch).  ProvenanceError when it
    is not available."""
    cache = cat.InputCache.user(allow_fetch=False)
    return str(cache.member(stm.CATALOGUE_ID, FSBL_ROLE).path)


def stub_path(pkgdir):
    """The built ROM stub next to the extension's package directory."""
    return os.path.join(pkgdir, 'machines', 'stm32mp1_rom_stub.bin')


def build_args(log, fsbl):
    """The `stm32mp157c_dk2.build` arguments of the S1 boot."""
    return {'console': {'kind': 'file', 'path': os.path.abspath(log)},
            'sdcard': {'generate': {}, 'snapshot': True},
            'firmware': [{'target': 'rom', 'path': fsbl,
                          'format': 'stm32-v1'}]}


def boot(pkgdir, log, *, until=MODEL_LINE, wait=WAIT, fsbl=None,
         target='arm', icount=None):
    """
    Spawn the DK2 with the S1 boot (`build_args`) under ``-icount
    icount`` (default `ICOUNT`; ``'none'``: no icount,
    `eth.icount_arg`), wait up to ``wait``
    seconds for ``until`` (a regular expression) on the console log
    ``log``, and close the machine.  Returns (found, console text,
    ``info registers`` when not found, the child's output, the ``data``
    of every QMP ``RESET`` event: the machine-ready reset sends none, a
    guest reset such as the RCC's ``MPSYSRST`` one with reason
    ``guest-reset``).
    """
    # pylint: disable=import-outside-toplevel
    from pyqemu.board import Machine
    if fsbl is None:
        fsbl = fsbl_path()
    pat = re.compile(until)
    found = False
    regs = ''
    with Machine.spawn(target, 'pyqemu.machines.stm32mp157c_dk2:build',
                       cpus=2, icount=eth.icount_arg(icount, ICOUNT),
                       tcg_thread=TCG_THREAD,
                       pythonpath=[pkgdir, SRCROOT, TESTS],
                       build_args=build_args(log, fsbl),
                       launch_timeout=LAUNCH_TIMEOUT) as p:
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            if os.path.isfile(log):
                with open(log, 'r', errors='replace') as fh:
                    if pat.search(fh.read()):
                        found = True
                        break
            time.sleep(0.5)
        if not found:
            regs = p.qmp('human-monitor-command',
                         **{'command-line': 'info registers'})
        resets = [e.get('data', {}) for e in p.events.drain()
                  if e.get('event') == 'RESET']
    text = ''
    if os.path.isfile(log):
        with open(log, 'r', errors='replace') as fh:
            text = fh.read()
    return found, text, regs, p.output or '', resets


class Console:
    """
    The interactive UART4 console of a network-stage boot: a client of
    the board's ``socket`` console chardev at ``path`` whose output QEMU
    also copies to ``log`` (``logfile``, written even before the client
    connects).  A daemon thread drains the socket (an unread socket
    would block the UART); the waits read ``log``.
    """

    def __init__(self, path, log):
        self.log = log
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.connect(path)
        self._thread = threading.Thread(target=self._drain, daemon=True,
                                        name='console-drain')
        self._thread.start()

    def _drain(self):
        try:
            while self.sock.recv(65536):
                pass
        except OSError:
            pass

    def text(self):
        """The console output so far."""
        if not os.path.isfile(self.log):
            return ''
        with open(self.log, 'r', errors='replace') as fh:
            return fh.read()

    def wait(self, pattern, timeout, start=0, stall=ETH_STALL):
        """
        Wait up to ``timeout`` seconds for ``pattern`` (a regular
        expression) in the output from offset ``start``; returns the
        match, or None on the timeout or when the log has not grown for
        ``stall`` seconds (reported as such by the caller).
        """
        pat = re.compile(pattern, re.M)
        deadline = time.monotonic() + timeout
        last, grown = -1, time.monotonic()
        while time.monotonic() < deadline:
            text = self.text()
            m = pat.search(text, start)
            if m:
                return m
            if len(text) != last:
                last, grown = len(text), time.monotonic()
            elif time.monotonic() - grown > stall:
                return None
            time.sleep(0.5)
        return None

    def send(self, text):
        """Type ``text`` (str) on the console."""
        self.sock.sendall(text.encode())

    def close(self):
        """Disconnect."""
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()
        self._thread.join(5)


def no_resize_boot_cmd():
    """
    (the U-Boot command that boots the DK2 extlinux entry without its
    resize initrd, its source): derived (`eth.parse_extlinux`,
    `eth.uboot_boot_cmd`) from the cached pinned bootfs member's
    `eth.EXTLINUX_PATH`, read with debugfs (e2fsprogs; no mount, no
    privilege); else the copy `eth.UBOOT_BOOT_NO_RESIZE` (no debugfs,
    or the member is not cached or unreadable), source 'fixed'.
    """
    debugfs = shutil.which('debugfs') or next(
        (p for p in ('/sbin/debugfs', '/usr/sbin/debugfs')
         if os.access(p, os.X_OK)), None)
    if debugfs is not None:
        try:
            cache = cat.InputCache.user(allow_fetch=False)
            image = str(cache.member(stm.CATALOGUE_ID, BOOTFS_ROLE).path)
            out = subprocess.run([debugfs, '-R', f'cat {eth.EXTLINUX_PATH}',
                                  image], check=True, capture_output=True,
                                 text=True, timeout=60).stdout
            entry = eth.parse_extlinux(out)
            return eth.uboot_boot_cmd(entry, eth.EXTLINUX_DTB), 'bootfs'
        except (ProvenanceError, OSError, ValueError,
                subprocess.SubprocessError):
            pass
    return eth.UBOOT_BOOT_NO_RESIZE, 'fixed'


def eth_icount():
    """The -icount of the network-stage boot: PYQEMU_ETH_ICOUNT, else
    `ETH_ICOUNT`; None for ``none`` (no icount, host-paced virtual
    clock)."""
    return eth.icount_arg(os.environ.get('PYQEMU_ETH_ICOUNT') or None,
                          ETH_ICOUNT)


def _stage(result, name, t0):
    result['stages'].append((name, round(time.monotonic() - t0, 1)))


def eth_boot(pkgdir, log, mode, *, icount=None, uboot=True,
             wait=ETH_WAIT, tap=None, resize=False):
    """
    The network-stage boot (D92 A3): spawn the DK2 with the S1 boot,
    the console on an interactive socket chardev (copied to ``log``) and
    the NIC on the ``mode`` topology: 'mock', a stream netdev to an
    `eth.StreamPeer` (ARP/ICMP/UDP echo) in this process; 'tap', the
    pre-created T1 tap ``tap`` (`eth.TAP_DEFAULT`) with this process's
    `eth.HostEcho` on 192.0.2.1 and a host ping of the guest.  With
    ``uboot``, stop U-Boot's autoboot, ping the host from U-Boot (D92
    Q12) and boot on (``resize``: U-Boot's ``boot``, the vendor chain
    with its first-boot resize initrd; else `no_resize_boot_cmd`);
    then log in as root at ``login:`` and type the
    guest snippet (`eth.snippet_lines`).  ``icount`` None is the
    `eth_icount` default; ``'none'`` runs without icount.  Returns a
    dict: ``ok`` (every marker of the mode seen), ``markers``,
    ``uboot`` (None not tried, else whether U-Boot printed "is alive"),
    ``failed`` (the step that timed out, or None), ``stages`` ((name,
    host seconds since the spawn)), ``peer`` (mock: the responder
    counts), ``host_ping`` (tap: the host ping's exit status),
    ``icount``, ``text`` and ``output``.
    """
    # pylint: disable=import-outside-toplevel,too-many-locals
    # pylint: disable=too-many-branches,too-many-statements
    from pyqemu.board import Machine
    icount = eth_icount() if icount is None else \
        eth.icount_arg(icount, ETH_ICOUNT)
    result = {'ok': False, 'markers': set(), 'uboot': None,
              'failed': None, 'stages': [], 'peer': None,
              'host_ping': None, 'icount': icount or 'none',
              'text': '', 'output': ''}
    tmp = tempfile.mkdtemp(prefix='u493-')
    csock = os.path.join(tmp, 'console.sock')
    peer = host = None
    if mode == 'mock':
        esock = os.path.join(tmp, 'eth.sock')
        peer = eth.StreamPeer(esock)
        netdev = {'kind': 'stream',
                  'addr': {'type': 'unix', 'path': esock}}
    else:
        tap = tap or eth.TAP_DEFAULT
        host = eth.HostEcho()
        netdev = {'kind': 'tap', 'ifname': tap, 'script': 'no',
                  'downscript': 'no'}
    args = build_args(log, fsbl_path())
    args['console'] = {'kind': 'socket', 'path': csock,
                       'logfile': os.path.abspath(log)}
    args['eth'] = netdev
    t0 = time.monotonic()
    con = None
    try:
        with Machine.spawn('arm', 'pyqemu.machines.stm32mp157c_dk2:build',
                           cpus=2, icount=icount, tcg_thread=TCG_THREAD,
                           pythonpath=[pkgdir, SRCROOT, TESTS],
                           build_args=args,
                           launch_timeout=LAUNCH_TIMEOUT) as p:
            con = Console(csock, log)
            _eth_session(con, mode, result, t0, uboot, wait, resize)
            result['output'] = p.output or ''
            if result['failed']:
                result['regs'] = p.qmp(
                    'human-monitor-command',
                    **{'command-line': 'info registers -a'})
        result['output'] = p.output or result['output']
    finally:
        if con is not None:
            con.close()
        if peer is not None:
            result['peer'] = peer.counts
            peer.close()
        if host is not None:
            result['host_served'] = host.served
            host.close()
        try:
            os.unlink(csock)
        except OSError:
            pass
        try:
            os.rmdir(tmp)
        except OSError:
            pass
    result['text'] = con.text() if con is not None else ''
    result['markers'] = eth.markers(result['text'])
    result['ok'] = result['failed'] is None and \
        set(eth.MODE_MARKERS[mode]) <= result['markers']
    return result


def _eth_session(con, mode, result, t0, uboot, wait, resize):
    """The console steps of `eth_boot`; sets result['failed'] on a
    timeout or stall."""
    # pylint: disable=too-many-arguments,too-many-positional-arguments
    deadline = t0 + wait

    def left():
        return max(1.0, deadline - time.monotonic())

    def step(name, pattern, start=0, timeout=None):
        m = con.wait(pattern, min(timeout or left(), left()), start)
        if m is None:
            result['failed'] = name
        else:
            _stage(result, name, t0)
        return m

    pos = 0
    if uboot:
        m = step('uboot-autoboot', re.escape(UBOOT_AUTOBOOT_LINE))
        if m is None:
            return
        con.send(' ')
        m = step('uboot-prompt', re.escape(UBOOT_PROMPT), m.end(), 120)
        if m is None:
            return
        con.send(f'setenv ipaddr {eth.GUEST_IP}; setenv netmask '
                 f'255.255.255.0; ping {eth.HOST_IP}\r')
        m = step('uboot-ping', UBOOT_PING_END, m.end(), 300)
        if m is None:
            return
        result['uboot'] = m.group(0) == 'is alive'
        result['uboot_line'] = m.group(0)
        if resize:
            con.send('boot\r')
        else:
            cmd, result['boot_cmd'] = no_resize_boot_cmd()
            con.send(cmd + '\r')
        pos = m.end()
    m = step('login', r'login: ', pos)
    if m is None:
        return
    m = _login(con, result, t0, m.start(), min(ETH_LOGIN_WAIT, left()))
    if m is None:
        return
    con.send("PS1='ETH''SH> '\r")
    m = step('ps1', r'^ETHSH> ', m.end(), 120)
    if m is None:
        return
    for i, line in enumerate(eth.snippet_lines(mode)):
        con.send(line + '\r')
        m = step(f'line{i}', r'^ETHSH> ', m.end(), ETH_LINE_WAIT)
        if m is None:
            return
        if mode == 'tap' and 'ETH-LINK=' in line:
            # the host side pings the guest once its address is up
            ping = subprocess.run(['ping', '-c', '3', '-W', '2',
                                   eth.GUEST_IP], check=False,
                                  capture_output=True, text=True,
                                  timeout=60)
            result['host_ping'] = ping.returncode
            result['host_ping_out'] = ping.stdout
            _stage(result, 'host-ping', t0)


class _End:
    # pylint: disable=too-few-public-methods
    def __init__(self, end):
        self._end = end

    def end(self):
        return self._end


def _login(con, result, t0, start, timeout, stall=ETH_STALL):
    """
    Log in on the console from offset ``start`` (`eth.Login`: wait for
    the automatic root login, through a getty restart after "Login
    timed out"; type ``root`` at a bare prompt).  Returns an object whose
    ``end()`` is the shell prompt's end, or None (result['failed'] =
    'shell') on the timeout or a stall.
    """
    # pylint: disable=too-many-arguments,too-many-positional-arguments
    login = eth.Login(start)
    deadline = time.monotonic() + timeout
    last, grown = -1, time.monotonic()
    while time.monotonic() < deadline:
        text = con.text()
        now = time.monotonic()
        action, end = login.step(text, now)
        if action == 'shell':
            result['login'] = {'typed': len(login.typed),
                               'timeouts': login.timeouts,
                               'autologins': login.autologins}
            _stage(result, 'shell', t0)
            return _End(end)
        if action == 'type':
            con.send('root\r')
        if len(text) != last:
            last, grown = len(text), now
        elif now - grown > stall:
            break
        time.sleep(0.5)
    result['failed'] = 'shell'
    result['login'] = {'typed': len(login.typed),
                       'timeouts': login.timeouts,
                       'autologins': login.autologins}
    return None


def _skip():
    if os.environ.get('PYQEMU_OSTL_TEST') != '1':
        return 'PYQEMU_OSTL_TEST=1 is not set'
    if not PKGDIR:
        return 'PYQEMU_PKGDIR (the <build>/pyqemu directory) is not set'
    if MODULE.split('_qemu_', 1)[-1] != 'arm':
        return 'the boot uses the arm target'
    if not os.path.isfile(stub_path(PKGDIR)) and \
            not os.environ.get('PYQEMU_STM32MP1_ROM_STUB'):
        return f'the ROM stub {stub_path(PKGDIR)} is not built'
    reason = tm._skip_svd() or tm._skip_ostl()  # noqa  pylint: disable=W0212
    if reason:
        return reason
    try:
        fsbl_path()
    except ProvenanceError as e:
        return f'the pinned FSBL is not available ({e})'
    return None


def test_bl2_model_line():
    """
    S1: the pinned BL2 starts, prints the DK2 Model line and logs the
    board's BootAPIContext auth_status.
    """
    with tempfile.TemporaryDirectory(prefix='u460-') as tmp:
        log = os.path.join(tmp, 'console.log')
        # wait for the later of the two lines; BL2 prints it after Model
        found, text, regs, output, _resets = boot(PKGDIR, log,
                                                  until=AUTH_LINE)
    print(text)
    assert not any(r in output for r in SANITIZER_REPORTS), output
    assert found, f'no {AUTH_LINE!r} on the console:\n{text}\n{regs}'
    assert 'NOTICE:  CPU: STM32MP157C' in text, text
    assert MODEL_LINE in text, text


def test_bl2_boots_bl32():
    """
    S3: BL2 reads the PMIC version, boots from SDMMC1 instance 1,
    passes stm32mp1_ddr_init (it logs the DDR size), loads the FIP and
    boots BL32, and OP-TEE prints its early console line.  S4: OP-TEE's
    primary CPU init gets past the TZC-400 probe and the TIM15
    calibration without an abort or panic, hands over to the normal
    world, and U-Boot prints its banner and DRAM size.
    """
    with tempfile.TemporaryDirectory(prefix='u469-') as tmp:
        log = os.path.join(tmp, 'console.log')
        found, text, regs, output, resets = boot(
            PKGDIR, log, until=re.escape(UBOOT_DRAM_LINE), wait=S4_WAIT)
    print(text)
    assert not any(r in output for r in SANITIZER_REPORTS), output
    assert found, \
        f'no {UBOOT_DRAM_LINE!r} on the console:\n{text}\n{regs}'
    order = (MODEL_LINE, AUTH_LINE, PMIC_LINE, *SDMMC_LINES, DDR_LINE,
             BL32_LINE, OPTEE_LINE, OPTEE_INIT_LINE, OPTEE_DT_LINE,
             OPTEE_PROFILE_LINE, OPTEE_NW_LINE, UBOOT_LINE,
             UBOOT_DRAM_LINE)
    for line in order:
        assert line in text, (line, text)
    assert [text.index(x) for x in order] == \
        sorted(text.index(x) for x in order), text
    # BL2 only: OP-TEE's own output after the handoff is a later stage
    bl2 = text[:text.index(OPTEE_LINE)]
    assert 'PANIC' not in bl2 and 'ERROR:' not in bl2, bl2
    # S4: no OP-TEE abort or panic from its start to the U-Boot banner
    # (U472: the TZC-400 byte reads, the TIM15 calibration)
    tee = text[text.index(OPTEE_LINE):text.index(UBOOT_LINE)]
    assert 'E/TC:' not in tee and 'Panic' not in tee, tee
    # and no reset restarted the chain: no QMP RESET event (a guest
    # reset, e.g. OP-TEE's panic through RCC MPSYSRST, sends one), and,
    # as the reset reloads the mask-ROM handoff (D89 2A), BL2 ran once
    assert resets == [], resets
    assert text.count(BL2_CPU_LINE) == 1, text
    assert text.count(BL32_LINE) == 1, text
    # D89: the USER button reads released: no download mode (U-Boot
    # prints the line after DRAM, so this holds up to where we stop)
    assert UBOOT_DOWNLOAD_LINE not in text, text


def _skip_eth():
    """Why the network stage does not run, or None (the mode is
    `eth.eth_mode`'s)."""
    mode = eth.eth_mode()
    if mode is None:
        return f'{eth.ETH_ENV}=mock|tap is not set'
    reason = _skip()
    if reason:
        return reason
    if mode == 'tap':
        tap = os.environ.get(eth.TAP_ENV, eth.TAP_DEFAULT)
        problem = eth.tap_problem(tap)
        if problem:
            return (f'the T1 tap is not usable ({problem}); manual, '
                    f'once as root: ' + '; '.join(eth.tap_setup(tap)))
    return None


def report_eth(result):
    """Print the network-stage record of `eth_boot`."""
    print(f'ETH icount={result["icount"]} uboot={result["uboot"]} '
          f'({result.get("uboot_line")}) failed={result["failed"]}')
    print(f'ETH stages (host s since spawn): {result["stages"]}')
    print(f'ETH boot command source: {result.get("boot_cmd")}; login: '
          f'{result.get("login")}')
    print(f'ETH markers: {sorted(result["markers"])}')
    if result['peer'] is not None:
        print(f'ETH mock peer: {result["peer"]}')
    if result['host_ping'] is not None:
        print(f'ETH host ping rc={result["host_ping"]}')
    for line in result['text'].splitlines():
        if re.match(r'(ETH-|.*stm32-dwmac|.*RTL8211F|.*Link is)', line):
            print(f'ETH console: {line.rstrip()}')


def test_eth_network():
    """
    D92 A3: the DK2 boots to Linux with its NIC on the selected
    topology (PYQEMU_ETH_TEST=mock|tap), U-Boot pings the host (Q12),
    and the guest snippet brings end0 up, pings the host and echoes
    over UDP (and TCP on the tap); stmmac and the RTL8211F probe.
    """
    mode = eth.eth_mode()
    with tempfile.TemporaryDirectory(prefix='u493-') as tmp:
        log = os.environ.get('PYQEMU_ETH_LOG') or \
            os.path.join(tmp, 'console.log')
        result = eth_boot(PKGDIR, log, mode,
                          tap=os.environ.get(eth.TAP_ENV))
    report_eth(result)
    text, output = result['text'], result['output']
    assert not any(r in output for r in SANITIZER_REPORTS), output
    assert result['failed'] is None, \
        f'stopped at {result["failed"]}:\n{text}\n{result.get("regs")}'
    assert 'Cannot register the MDIO bus' not in text, text
    assert 'RTL8211F' in text, text
    assert result['uboot'], result.get('uboot_line')
    missing = set(eth.MODE_MARKERS[mode]) - result['markers']
    assert not missing, (missing, text)
    if mode == 'tap':
        assert result['host_ping'] == 0, result.get('host_ping_out')


def main():
    global PKGDIR, MODULE  # pylint: disable=global-statement
    parser = argparse.ArgumentParser()
    parser.add_argument('--pkgdir', default=PKGDIR)
    parser.add_argument('--module', default=MODULE)
    parser.add_argument('--log', default=None,
                        help='boot once, keeping this console log')
    parser.add_argument('--until', default=MODEL_LINE)
    parser.add_argument('--wait', type=float, default=WAIT)
    parser.add_argument('--icount', default=None,
                        help=f'the -icount of a --log boot (default '
                             f'{ICOUNT}; with --eth {ETH_ICOUNT}; '
                             f'"none": no icount)')
    parser.add_argument('--eth-stage', action='store_true',
                        help=f'run only the network stage '
                             f'(test_eth_network; {eth.ETH_ENV})')
    parser.add_argument('--eth', choices=eth.ETH_MODES, default=None,
                        help='with --log: a network-stage boot of this '
                             'topology, then report it')
    parser.add_argument('--no-uboot', action='store_true',
                        help='with --eth: skip the U-Boot ping (and boot '
                             'the vendor chain with its resize initrd)')
    parser.add_argument('--resize-initrd', action='store_true',
                        help='with --eth: boot on with U-Boot\'s "boot" '
                             '(the first-boot resize initrd)')
    args = parser.parse_args()
    PKGDIR, MODULE = args.pkgdir, args.module
    try:
        eth.icount_arg(args.icount, ICOUNT)
    except ValueError as e:
        parser.error(str(e))
    if args.eth_stage:
        try:
            reason = _skip_eth()
        except ValueError as e:
            print(f'FAIL test_eth_network: {e}')
            return 1
        if reason:
            print(f'SKIP test_eth_network: {reason}')
            return 77
        try:
            test_eth_network()
        except Exception:  # pylint: disable=broad-except
            print('FAIL test_eth_network')
            traceback.print_exc()
            return 1
        print('PASS test_eth_network')
        return 0
    reason = _skip()
    if reason:
        print(f'SKIP test_bl2_model_line, test_bl2_boots_bl32: {reason}')
        return 77
    if args.log and args.eth:
        result = eth_boot(PKGDIR, args.log, args.eth, icount=args.icount,
                          uboot=not args.no_uboot, wait=args.wait,
                          tap=os.environ.get(eth.TAP_ENV),
                          resize=args.resize_initrd)
        report_eth(result)
        if result['failed']:
            print(result.get('regs', ''))
        print(result['output'], file=sys.stderr)
        return 0 if result['ok'] else 1
    if args.log:
        found, text, regs, output, _resets = boot(
            PKGDIR, args.log, until=args.until, wait=args.wait,
            icount=args.icount)
        print(text)
        if not found:
            print(regs)
            print(output, file=sys.stderr)
        return 0 if found else 1
    failed = 0
    for test in (test_bl2_model_line, test_bl2_boots_bl32):
        try:
            test()
            print(f'PASS {test.__name__}')
        except Exception:  # pylint: disable=broad-except
            print(f'FAIL {test.__name__}')
            traceback.print_exc()
            failed += 1
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
