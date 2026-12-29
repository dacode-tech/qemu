#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# The console transport (D80 console option A; U443): a UART attached to
# a separately running chardev.
#
# - pure Python: pyqemu.board.ChardevInfo, parsed from QEMU's
#   query-chardev descriptions; the STM32MP157C-DK2 IR with its console
#   UART4 (SVD USART4) as the C stm32l4x5-uart, gated, on GIC SPI 52,
#   with and without a console chardev (over the pinned ST SVD when it
#   is available; the synthetic SVD has no USART4);
# - Machine.local in a fresh child: Machine.add_chardev (file, pty with
#   a symlink, Unix and TCP socket servers, a log file), its argument
#   checks before QEMU (no poison), the hook-only rule, a Chardev on a
#   device's chardev property, and a stm32l4x5-uart on a file chardev:
#   UE/TE/RE and TEACK/REACK, guest TX bytes in the file and the log
#   file, TXE/TC, and the UART interrupt line (TXEIE, TCIE, ICR.TCCF)
#   seen by a Python peripheral's GPIO input; at close the pty symlink
#   and the Unix socket are gone; a chardev QEMU cannot open fails the
#   construction (D26);
# - Machine.spawn: a guest that echoes two UARTs (the case of each byte
#   swapped) on a Unix socket chardev and on a pty, found through
#   SpawnedMachine.chardevs(), so host bytes reach the guest (RXNE, RDR)
#   and its replies come back;
# - the DK2 over the pinned ST SVD, spawned with build_args={'console':
#   {'kind': 'socket', 'path': ...}}: the console chardev on UART4
#   (QOM chardev property), a secure guest at the ROM that echoes it,
#   and UART4's RXNE interrupt pending on GIC SPI 52 (RXNEIE) until the
#   guest reads RDR.
#
# Run, with the build tree's pyvenv (on an ASan/UBSan build, with the
# environment of tests/pyqemu/meson.build):
#
#   <build>/pyvenv/bin/python3 tests/pyqemu/test_console.py \
#       --pkgdir <build>/pyqemu [--module qemu._qemu_arm]
#
# Without --pkgdir (or PYQEMU_PKGDIR) the machine scenarios are skipped;
# the DK2 ones are skipped when the pinned SVD is not available locally
# (PYQEMU_STM32MP157_SVD or the user input cache, D22).

import argparse
import json
import os
import re
import select
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import traceback
import tty

PKGDIR = os.environ.get('PYQEMU_PKGDIR')
MODULE = os.environ.get('PYQEMU_MODULE', 'qemu._qemu_arm')
SVD_ENV = 'PYQEMU_STM32MP157_SVD'
TESTS = os.path.dirname(os.path.abspath(__file__))
SRCROOT = os.path.dirname(os.path.dirname(TESTS))
WHEEL = os.path.join(SRCROOT, 'python', 'wheels',
                     'qemu_qmp-0.0.6-py3-none-any.whl')
for p in (WHEEL, os.path.join(SRCROOT, 'python'), SRCROOT, TESTS):
    if p not in sys.path:
        sys.path.insert(0, p)
sys.dont_write_bytecode = True

# pylint: disable=wrong-import-position
from pyqemu.board import ChardevInfo  # noqa: E402
from pyqemu.catalogue import InputCache  # noqa: E402
from pyqemu.ir import ProvenanceError  # noqa: E402
from pyqemu.machines import stm32mp157c_dk2 as dk2  # noqa: E402
import stm32mp157_synth as synth  # noqa: E402

SANITIZER_REPORTS = ('ERROR: AddressSanitizer', 'ERROR: LeakSanitizer',
                     'runtime error:')
UART = 'stm32l4x5-uart'
# USART v2 registers and bits (RM0351, RM0436)
CR1, ISR, ICR, RDR, TDR = 0x00, 0x1c, 0x20, 0x24, 0x28
UE, RE, TE, RXNEIE, TCIE, TXEIE = 1, 4, 8, 0x20, 0x40, 0x80
RXNE, TC, TXE = 0x20, 0x40, 0x80
TEACK, REACK = 1 << 21, 1 << 22
TCCF = 0x40
_SVD = []


# --- pure Python -----------------------------------------------------------

def test_chardev_info():
    """ChardevInfo parses QEMU's query-chardev filename forms."""
    i = ChardevInfo('c', 'pty:/dev/pts/7')
    assert (i.pty, i.unix, i.tcp, i.connected) == \
        ('/dev/pts/7', None, None, None)
    i = ChardevInfo('c', 'disconnected:unix:/tmp/x.sock,server=on')
    assert (i.pty, i.unix, i.tcp, i.connected) == \
        (None, '/tmp/x.sock', None, False)
    i = ChardevInfo('c', 'unix:/tmp/x.sock,server=on')
    assert (i.unix, i.connected) == ('/tmp/x.sock', True)
    # the path is not escaped: commas in it survive
    i = ChardevInfo('c', 'disconnected:unix:/tmp/a,b.sock,server=on')
    assert i.unix == '/tmp/a,b.sock', i.unix
    i = ChardevInfo('c', 'unix:@x,y,abstract=on,tight=on,server=on')
    assert i.unix == '@x,y', i.unix
    i = ChardevInfo('c', 'disconnected:tcp:127.0.0.1:40123,server=on')
    assert (i.tcp, i.connected) == (('127.0.0.1', 40123), False)
    i = ChardevInfo('c', 'tcp:127.0.0.1:40123,server=on <-> '
                    '127.0.0.1:51000')
    assert (i.tcp, i.connected) == (('127.0.0.1', 40123), True)
    i = ChardevInfo('c', 'disconnected:tcp:[::1]:5555,server=on')
    assert i.tcp == ('::1', 5555)
    i = ChardevInfo('c', 'file')
    assert (i.pty, i.unix, i.tcp, i.connected) == (None, None, None, None)
    assert ChardevInfo('a', 'file') == ChardevInfo('a', 'file')
    assert ChardevInfo('a', 'file') != ChardevInfo('b', 'file')


def svd():
    """The imported pinned SVD, or None when it is not available."""
    if not _SVD:
        try:
            _SVD.append(dk2.load_svd(InputCache.user(allow_fetch=False),
                                     local=os.environ.get(SVD_ENV) or None))
        except ProvenanceError as e:
            _SVD.append(None)
            print(f'note: no STM32MP157 SVD ({e})')
    return _SVD[0]


def _skip_svd():
    if svd() is None:
        return 'the pinned STM32MP157 SVD is not available locally'
    return None


def test_dk2_ir_synthetic():
    """The synthetic SVD has no USART4: no console UART, no clock."""
    plan = dk2.prepare_machine(synth.svd(), strict_gates=False,
                               console='console')
    assert not [d for d in plan.machine.devices
                if d.qom_type == dk2.UART_TYPE]
    assert dk2.UART_CLOCK not in {c.id for c in plan.machine.clocks}


def test_dk2_ir():
    """UART4 is the C stm32l4x5-uart, gated, on SPI 52 (pure Python)."""
    for console, props in ((None, {}), ('console', {'chardev': 'console'})):
        plan = dk2.prepare_machine(svd(), console=console)
        assert not plan.diagnostics, plan.diagnostics
        devs = {d.id: d for d in plan.machine.devices}
        u = devs['usart4']
        assert (u.impl, u.qom_type, dict(u.props)) == \
            ('qom', dk2.UART_TYPE, props), u
        # behind its DECPROT 32 gate (UART4), at offset 0 of its view
        assert [(x.base, x.size, x.container) for x in u.mmio] == \
            [(0, dk2.UART_MMIO_SIZE, 'usart4-bus')], u.mmio
        gate = devs['usart4-gate']
        assert gate.mmio[0].base == 0x4001_0000, gate.mmio
        assert u.clock_in['clk'].clock == dk2.UART_CLOCK
        clocks = {c.id: c for c in plan.machine.clocks}
        assert clocks[dk2.UART_CLOCK].hz == dk2.UART_CLOCK_HZ
        links = [x for x in plan.machine.irq_links
                 if x.source.device == 'usart4']
        assert [(x.source.line, x.target.device, x.target.line)
                for x in links] == [('irq', 'gic', 52)], links
        # the other U(S)ARTs stay SVD stubs
        assert devs['usart2'].impl == 'svd_stub'
    for bad in (1, b'console'):
        try:
            dk2.machine_ir(svd(), console=bad)
        except TypeError:
            pass
        else:
            raise AssertionError(f'console={bad!r} accepted')


test_dk2_ir.skip = _skip_svd


# --- machines ----------------------------------------------------------------

PROBE = r'''
from pyqemu.board import *


class Probe(Peripheral):
    """One GPIO input; register 0 reads its level."""

    REGIONS = (MMIORegion('probe', 0x10, valid=AccessSize(4, 4),
                          impl=AccessSize(4, 4)),)
    GPIO_INPUTS = 1

    def reset(self, kind):
        pass

    def read(self, region, offset, size, attrs):
        return int(self.handle.input_level(0))

    def gpio_input(self, line, level):
        pass
'''

CHILD_API = PROBE + r'''
import json, os, sys
D = sys.argv[1]
out = {}
BASE, PROBE_BASE = 0x4001_0000, 0x5000_0000


def err(fn, *a, **kw):
    try:
        fn(*a, **kw)
    except Exception as e:  # pylint: disable=broad-except
        return type(e).__name__
    return 'none'


def build(m):
    m.add_cpu('cortex-a15-arm-cpu')
    m.add_ram('ram', 0, 0x10000)
    con = m.add_chardev('con', 'file', path=os.path.join(D, 'out.txt'),
                        logfile=os.path.join(D, 'log.txt'))
    pty = m.add_chardev('tty', 'pty', path=os.path.join(D, 'tty'))
    tcp = m.add_chardev('tcp', 'socket', port=0)
    unix = m.add_chardev('unix', 'socket', path=os.path.join(D, 'u.sock'))
    out['wrappers'] = [repr(con), con.path, con.kind, con.host_path,
                       con.filename, pty.kind, tcp.host_path,
                       unix.host_path]
    out['pty'] = [pty.pty, os.path.realpath(os.path.join(D, 'tty'))]
    out['tcp'] = [tcp.tcp[0], tcp.tcp[1] > 0, tcp.info().connected]
    out['unix'] = [unix.info().unix, unix.info().connected,
                   os.path.exists(os.path.join(D, 'u.sock'))]
    out['names'] = sorted(m.chardevs)
    # refused before QEMU: nothing is poisoned
    out['errs'] = [
        err(m.add_chardev, 'con', 'pty'),
        err(m.add_chardev, '0x', 'pty'),
        err(m.add_chardev, 'pyqemu-qmp', 'pty'),
        err(m.add_chardev, 7, 'pty'),
        err(m.add_chardev, 'x', 'serial'),
        err(m.add_chardev, 'x', 'file'),
        err(m.add_chardev, 'x', 'file', path=''),
        err(m.add_chardev, 'x', 'file', path='/tmp/y', port=1),
        err(m.add_chardev, 'x', 'pty', append=True),
        err(m.add_chardev, 'x', 'pty', port=3),
        err(m.add_chardev, 'x', 'socket'),
        err(m.add_chardev, 'x', 'socket', path='/tmp/s', port=1),
        err(m.add_chardev, 'x', 'socket', path='/tmp/s', host='h'),
        err(m.add_chardev, 'x', 'socket', port=70000),
        err(m.add_chardev, 'x', 'socket', port=True),
        err(m.add_chardev, 'x', 'pty', logappend=True),
        err(m.add_chardev, 'x', 'pty', append='no'),
        err(m.add_chardev, 'x', 'file', path=3),
        err(m.add_chardev, 'x', 'socket', path='/tmp/a\0b')]
    k = m.clock('uart_k', 64_000_000)
    uart = Device('stm32l4x5-uart', chardev=con)
    uart.clock_in('clk').connect(k)
    m.attach(uart, name='uart')
    uart.mmio[0].map(BASE)
    out['prop'] = uart.props['chardev']
    # a Chardev on a property that is not a string one
    out['wrong'] = err(Device, 'pl011', **{'migrate-clk': con})
    probe = m.add_peripheral(Probe(), name='probe', base=PROBE_BASE)
    uart.irq_out[0].connect(probe.gpio_in(0))


with Machine.local('arm', build) as m:
    def rd(off):
        return int.from_bytes(m.memory.read(BASE + off, 4), 'little')

    def wr(off, v):
        m.memory.write(BASE + off, v.to_bytes(4, 'little'))

    def irq():
        return int.from_bytes(m.memory.read(PROBE_BASE, 4), 'little')

    out['outside'] = err(m.add_chardev, 'late', 'pty')
    out['reset'] = [rd(CR1), rd(ISR), irq()]
    wr(CR1, UE | RE | TE)
    out['enabled'] = [rd(ISR), irq()]
    for ch in b'U443\n':
        wr(TDR, ch)
    out['sent'] = [rd(ISR), irq()]
    wr(CR1, UE | RE | TE | TXEIE)
    out['txeie'] = irq()
    wr(CR1, UE | RE | TE | TCIE)
    out['tcie'] = irq()
    wr(ICR, TCCF)
    out['tccf'] = [rd(ISR) & TC, irq()]
    wr(CR1, 0)
    out['off'] = [rd(ISR), irq()]
    out['rx_empty'] = rd(ISR) & RXNE
    m.reset()
    out['after_reset'] = [rd(CR1), rd(ISR), irq()]
out['closed'] = [os.path.lexists(os.path.join(D, 'tty')),
                 os.path.exists(os.path.join(D, 'u.sock'))]
for f in ('out.txt', 'log.txt'):
    with open(os.path.join(D, f), 'rb') as fh:
        out[f] = fh.read().decode()
print(json.dumps(out))
'''

CHILD_REFUSED = r'''
import json, sys
from pyqemu.board import *
out = {}


def build(m):
    m.add_cpu('cortex-a15-arm-cpu')
    try:
        m.add_chardev('bad', 'file', path=sys.argv[1])
    except Exception as e:  # pylint: disable=broad-except
        out['err'] = type(e).__name__
    out['left'] = sorted(m.chardevs)


try:
    Machine.local('arm', build)
    out['result'] = 'built'
except Exception as e:  # pylint: disable=broad-except
    out['result'] = type(e).__name__
print(json.dumps(out))
'''

CONSTANTS = (f'CR1, ISR, ICR, RDR, TDR = {CR1}, {ISR}, {ICR}, {RDR}, {TDR}\n'
             f'UE, RE, TE, RXNEIE, TCIE, TXEIE = {UE}, {RE}, {TE}, '
             f'{RXNEIE}, {TCIE}, {TXEIE}\n'
             f'RXNE, TC, TXE, TCCF = {RXNE}, {TC}, {TXE}, {TCCF}\n')


def _skip_machine():
    if not PKGDIR:
        return 'PYQEMU_PKGDIR (the <build>/pyqemu directory) is not set'
    if MODULE.split('_qemu_', 1)[-1] != 'arm':
        return 'the scenario uses the arm target'
    return None


def run_child(script, *args, timeout=300):
    env = dict(os.environ)
    env['PYTHONPATH'] = os.pathsep.join([PKGDIR, SRCROOT, TESTS])
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    proc = subprocess.run([sys.executable, '-c', CONSTANTS + script, *args],
                          env=env, cwd=PKGDIR, check=False, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=timeout)
    assert proc.returncode == 0, (
        f'child exited with {proc.returncode}:\n{proc.stderr}')
    assert not any(r in proc.stderr for r in SANITIZER_REPORTS), (
        f'a sanitizer reported an error:\n{proc.stderr}')
    return json.loads(proc.stdout.splitlines()[-1]), proc.stderr


def test_chardev_api():
    """add_chardev kinds and checks; a UART's TX, status and IRQ."""
    d = tempfile.mkdtemp(prefix='u443-')
    try:
        out, _err = run_child(CHILD_API, d)
    finally:
        shutil.rmtree(d, ignore_errors=True)
    assert out['wrappers'] == [
        '<Chardev con file>', '/chardevs/con', 'file',
        os.path.join(d, 'out.txt'), 'file', 'pty', None,
        os.path.join(d, 'u.sock')], out
    pty, target = out['pty']
    assert pty.startswith('/dev/pts/') and target == pty, out
    assert out['tcp'] == ['127.0.0.1', True, False], out
    assert out['unix'] == [os.path.join(d, 'u.sock'), False, True], out
    assert out['names'] == ['con', 'tcp', 'tty', 'unix'], out
    assert out['errs'] == [
        'ValueError', 'ValueError', 'ValueError', 'TypeError',
        'ValueError', 'ValueError', 'ValueError', 'ValueError',
        'ValueError', 'ValueError', 'ValueError', 'ValueError',
        'ValueError', 'ValueError', 'TypeError', 'ValueError',
        'TypeError', 'TypeError', 'ValueError'], out
    assert out['prop'] == 'con', out
    assert out['wrong'] == 'TypeError', out
    assert out['outside'] == 'RuntimeError', out
    # reset: ISR TXE|TC (RM0351 0x020000C0, TCBGT included), IRQ low
    assert out['reset'] == [0, 0x0200_00c0, 0], out
    assert out['enabled'] == [0x0200_00c0 | TEACK | REACK, 0], out
    assert out['sent'] == [0x0200_00c0 | TEACK | REACK, 0], out
    assert out['txeie'] == 1 and out['tcie'] == 1, out
    assert out['tccf'] == [0, 0], out
    assert out['off'] == [0x0200_0080, 0], out
    assert out['rx_empty'] == 0, out
    assert out['after_reset'] == [0, 0x0200_00c0, 0], out
    # the pty symlink and the Unix socket are gone with the machine
    assert out['closed'] == [False, False], out
    assert out['out.txt'] == 'U443\n' and out['log.txt'] == 'U443\n', out


test_chardev_api.machine = True


def test_chardev_refused():
    """A file QEMU cannot open is a QEMUError that fails the build."""
    out, _err = run_child(CHILD_REFUSED, '/nonexistent-u443/dir/out.txt')
    assert out == {'err': 'QEMUError', 'left': [],
                   'result': 'ConstructionError'}, out


test_chardev_refused.machine = True


# --- guests ----------------------------------------------------------------

def _movw(rd, imm):
    return 0xe3000000 | (imm >> 12 & 0xf) << 16 | rd << 12 | imm & 0xfff


def _movt(rd, imm):
    return 0xe3400000 | (imm >> 12 & 0xf) << 16 | rd << 12 | imm & 0xfff


def _li(rd, value):
    return [_movw(rd, value & 0xffff), _movt(rd, value >> 16)]


def _str(rt, rn, off):
    return 0xe5800000 | rn << 16 | rt << 12 | off


def _ldr(rt, rn, off):
    return 0xe5900000 | rn << 16 | rt << 12 | off


def _tst(rn, imm):
    return 0xe3100000 | rn << 16 | imm


def _branch(cond, at, target):
    return cond << 28 | 0x0a000000 | (target - at - 2) & 0xffffff


EQ, NE, AL = 0x0, 0x1, 0xe


def echo_program(bases, result=None, pending=None):
    """
    A32 words: CPU0 enables each USART v2 at ``bases`` (UE, TE, RE,
    RXNEIE) and echoes every received byte with its case bit (0x20)
    flipped, polling RXNE and TXE; other CPUs spin.  With ``result``,
    it stores the word at ``pending`` (a GIC pending register) there
    after the enable, when RXNE is seen and after the RDR read, then
    the count of bytes echoed.
    """
    code = []
    fix = []

    def emit(*words):
        code.extend(words)

    emit(0xee100fb0,                    # mrc p15, 0, r0, c0, c0, 5
         0xe20010ff,                    # and r1, r0, #0xff
         0xe3510000)                    # cmp r1, #0
    fix.append((len(code), NE, 'hang'))
    emit(0)
    emit(0xe3a02000 | UE | TE | RE | RXNEIE)    # mov r2, #cr1
    for b in bases:
        emit(*_li(0, b), _str(2, 0, CR1))
    if result is not None:
        emit(*_li(7, result), *_li(6, pending), 0xe3a08000)  # mov r8, #0
        emit(_ldr(3, 6, 0), _str(3, 7, 0))
    loop = len(code)
    for i, b in enumerate(bases):
        emit(*_li(0, b), _ldr(3, 0, ISR), _tst(3, RXNE))
        fix.append((len(code), EQ, f'next{i}'))
        emit(0)
        if result is not None:
            emit(_ldr(3, 6, 0), _str(3, 7, 4))
        emit(_ldr(4, 0, RDR))
        if result is not None:
            emit(_ldr(3, 6, 0), _str(3, 7, 8),
                 0xe2888001,            # add r8, r8, #1
                 _str(8, 7, 12))
        emit(0xe2244020)                # eor r4, r4, #0x20
        wait = len(code)
        emit(_ldr(3, 0, ISR), _tst(3, TXE))
        emit(_branch(EQ, len(code), wait))
        emit(_str(4, 0, TDR))
        fix.append((None, None, f'next{i}', len(code)))
    emit(_branch(AL, len(code), loop))
    labels = {'hang': len(code)}
    emit(0xeafffffe)                    # hang: b .
    for f in fix:
        if f[0] is None:
            labels[f[2]] = f[3]
    for f in fix:
        if f[0] is not None:
            code[f[0]] = _branch(f[1], f[0], labels[f[2]])
    return code


ECHO_BASES = (0x4001_0000, 0x4001_1000)


def _echo_build(m, sock, pty):
    """Spawned child build: two UARTs (Unix socket, pty), the echo guest."""
    # pylint: disable=import-outside-toplevel
    from pyqemu.board import Device
    m.add_cpu('cortex-a15-arm-cpu')
    m.add_ram('ram', 0, 0x10000)
    words = echo_program(ECHO_BASES)
    m.memory.write_rom(0, struct.pack(f'<{len(words)}I', *words))
    k = m.clock('uart_k', 64_000_000)
    for i, chr_ in enumerate((m.add_chardev('sock', 'socket', path=sock),
                              m.add_chardev('tty', 'pty', path=pty))):
        uart = Device(UART, chardev=chr_)
        uart.clock_in('clk').connect(k)
        m.attach(uart, name=f'uart{i}')
        uart.mmio[0].map(ECHO_BASES[i])


def _read_exactly(fd_read, n, timeout=30.0):
    data = b''
    deadline = time.monotonic() + timeout
    while len(data) < n:
        left = deadline - time.monotonic()
        assert left > 0, f'timed out after {data!r}'
        chunk = fd_read(left)
        if chunk:
            data += chunk
    return data


def _sock_reader(s):
    def read(left):
        s.settimeout(left)
        return s.recv(64)
    return read


def _fd_reader(fd):
    def read(left):
        r, _, _ = select.select([fd], [], [], left)
        return os.read(fd, 64) if r else b''
    return read


def test_spawn_echo():
    """Host bytes reach the guest and back: Unix socket and pty."""
    # pylint: disable=import-outside-toplevel
    import pyqemu.board as board
    target = MODULE.split('_qemu_', 1)[-1]
    d = tempfile.mkdtemp(prefix='u443-')
    sock_path, pty_link = os.path.join(d, 'c.sock'), os.path.join(d, 'tty')
    try:
        with board.Machine.spawn(
                target, 'test_console:_echo_build',
                pythonpath=[PKGDIR, SRCROOT, TESTS],
                build_args={'sock': sock_path, 'pty': pty_link}) as p:
            before = p.chardevs()
            link = os.path.realpath(pty_link)
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.connect(before['sock'].unix)
            s.sendall(b'abc')
            got_sock = _read_exactly(_sock_reader(s), 3)
            after = p.chardevs()
            fd = os.open(before['tty'].pty, os.O_RDWR | os.O_NOCTTY)
            try:
                tty.setraw(fd)
                os.write(fd, b'xYz')
                got_pty = _read_exactly(_fd_reader(fd), 3)
            finally:
                os.close(fd)
            s.close()
        assert p.exitcode == 0, p.output
        assert not any(r in (p.output or '') for r in SANITIZER_REPORTS), \
            p.output
    finally:
        shutil.rmtree(d, ignore_errors=True)
    assert sorted(before) == ['sock', 'tty'], before
    assert before['sock'].unix == sock_path, before
    assert before['sock'].connected is False, before
    assert after['sock'].connected is True, after
    assert before['tty'].pty.startswith('/dev/pts/'), before
    assert link == before['tty'].pty, (link, before)
    assert got_sock == b'ABC', got_sock
    assert got_pty == b'XyZ', got_pty


test_spawn_echo.machine = True


# The DK2 console: a secure A32 guest at the ROM (CPU1 spins) echoes
# UART4 with RXNEIE set and records GICD_ISPENDR2 (GIC ids 64..95; SPI
# 52 is id 84, bit 20) in SYSRAM: after the enable, when RXNE is seen,
# after the RDR read, and the byte count.  A host read of the 2-CPU
# GIC distributor has no current_cpu (qemu:U407), hence the guest.
DK2_RESULT = 0x2FFC_0100
DK2_PENDING = dk2.GIC_BASE + 0x1000 + 0x200 + 4 * (84 // 32)
SPI52 = 1 << (84 % 32)


def _dk2_build(m, source, sock):
    """Spawned child build: the DK2 with a console, the echo guest."""
    # pylint: disable=import-outside-toplevel
    from pyqemu.construct import IRBuilder
    from pyqemu.peripheral import Attrs
    chr_ = m.add_chardev(dk2.CONSOLE_CHARDEV, 'socket', path=sock)
    words = echo_program((0x4001_0000,), DK2_RESULT, DK2_PENDING)
    b = IRBuilder(dk2.prepare_machine(dk2.load_svd(local=source or None),
                                      console=chr_.name), warn=None)
    b(m)
    b.result.views['secure'].write(
        0, struct.pack(f'<{len(words)}I', *words),
        attrs=Attrs(secure=True, debug=True))


def _xp(p, addr, n):
    out = p.qmp('human-monitor-command',
                **{'command-line': f'xp /{n}wx {addr:#x}'})
    words = [int(x, 16) for x in re.findall(r'0x([0-9a-fA-F]+)', out)]
    assert len(words) == n, out
    return words


def test_dk2_console():
    """DK2: the console chardev on UART4, RX/TX and SPI 52."""
    # pylint: disable=import-outside-toplevel
    import pyqemu.board as board
    target = MODULE.split('_qemu_', 1)[-1]
    d = tempfile.mkdtemp(prefix='u443-')
    sock_path = os.path.join(d, 'dk2.sock')
    try:
        with board.Machine.spawn(
                target, 'test_console:_dk2_build', cpus=2,
                pythonpath=[PKGDIR, SRCROOT, TESTS],
                build_args={'source': os.environ.get(SVD_ENV, ''),
                            'sock': sock_path}) as p:
            prop = p.qmp('qom-get', path='/machine/usart4',
                         property='chardev')
            typ = p.qmp('qom-get', path='/machine/usart4', property='type')
            info = p.chardevs()
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.connect(info['console'].unix)
            s.sendall(b'DkX')
            got = _read_exactly(_sock_reader(s), 3)
            words = _xp(p, DK2_RESULT, 4)
            s.close()
        assert p.exitcode == 0, p.output
        assert not any(r in (p.output or '') for r in SANITIZER_REPORTS), \
            p.output
    finally:
        shutil.rmtree(d, ignore_errors=True)
    assert prop == dk2.CONSOLE_CHARDEV and typ == dk2.UART_TYPE, (prop, typ)
    assert sorted(info) == ['console'], info
    assert got == b'dKx', got
    assert [bool(w & SPI52) for w in words[:3]] == [False, True, False], \
        [hex(w) for w in words]
    assert words[3] == 3, words


test_dk2_console.machine = True
test_dk2_console.skip = _skip_svd


def test_dk2_build_console():
    """DK2 build(console=...) through Machine.spawn build_args (file)."""
    # the guest TX/RX path of UART4 is test_dk2_console's
    # pylint: disable=import-outside-toplevel
    import pyqemu.board as board
    target = MODULE.split('_qemu_', 1)[-1]
    d = tempfile.mkdtemp(prefix='u443-')
    log = os.path.join(d, 'console.log')
    try:
        with board.Machine.spawn(
                target, 'pyqemu.machines.stm32mp157c_dk2:build', cpus=2,
                pythonpath=[PKGDIR, SRCROOT, TESTS],
                build_args={'console': {'kind': 'file', 'path': log}}) as p:
            prop = p.qmp('qom-get', path='/machine/usart4',
                         property='chardev')
            info = p.chardevs()
            made = os.path.exists(log)
        assert p.exitcode == 0, p.output
        assert not any(r in (p.output or '') for r in SANITIZER_REPORTS), \
            p.output
    finally:
        shutil.rmtree(d, ignore_errors=True)
    assert prop == dk2.CONSOLE_CHARDEV, prop
    assert sorted(info) == ['console'], info
    assert info['console'].filename == 'file', info
    assert made, log


test_dk2_build_console.machine = True
test_dk2_build_console.skip = _skip_svd


def main():
    global PKGDIR, MODULE  # pylint: disable=global-statement
    parser = argparse.ArgumentParser()
    parser.add_argument('--pkgdir', default=PKGDIR)
    parser.add_argument('--module', default=MODULE)
    parser.add_argument('-k', dest='only', default=None)
    args = parser.parse_args()
    PKGDIR, MODULE = args.pkgdir, args.module
    failed = ran = 0
    for name, fn in sorted(globals().items()):
        if not name.startswith('test_') or not callable(fn):
            continue
        if args.only and args.only not in name:
            continue
        reason = None
        if getattr(fn, 'machine', False):
            reason = _skip_machine()
        if reason is None and getattr(fn, 'skip', None) is not None:
            reason = fn.skip()
        if reason:
            print(f'SKIP {name}: {reason}')
            continue
        try:
            fn()
            ran += 1
            print(f'PASS {name}')
        except Exception:  # pylint: disable=broad-except
            failed += 1
            print(f'FAIL {name}')
            traceback.print_exc()
    if failed:
        return 1
    return 0 if ran else 77


if __name__ == '__main__':
    sys.exit(main())
