#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# The Cortex-M0 demo board and its UART firmware (qemu:D95 C1-C3, U506;
# .agents/knowledge/patterns/cortex-m0-uart-link.md sections 3, 4, 8):
#
# - T1 (pure Python, --firmware): the flat image of
#   pyqemu/machines/cortex_m0_uart_demo.S built by the
#   pyqemu-m0-uart-demo target: its size and vector table (initial SP =
#   the top of the 16 KiB SRAM, the Thumb reset vector, the UART handler
#   at vector 16 + 2, every other vector the fault handler);
# - the board IR (pure Python): pyqemu.machines.cortex_m0_demo's plan
#   (one CPU, the armv7m node, the UART on NVIC input 2) and its
#   argument checks;
# - with the extension, in a fresh child: Machine.local of the board,
#   the CPU the armv7m node created (Construction.cpus, Machine.cpus,
#   cpu_index 0), its reset state read from the flash image (SP and PC
#   from the vector table, again after a system reset);
# - T2: Machine.spawn of the board with its UART on a Unix socket
#   chardev and the demo firmware, the section 4 protocol from Python:
#   HELLO, PINGs (one with CRLF), SUM 1024 (a bulk transfer through the
#   6-byte UART FIFO and the firmware's RX ring), an unknown line, an
#   overlong line, STAT with the byte, line and error counts, in < 30 s;
# - T3 (--qemu): the same firmware and protocol on the stock
#   "qemu-system-arm -M microbit", which has the same memory map and
#   UART (the board-independence cross-check, C1 M-A).
#
# Run, with the build tree's pyvenv (on an ASan/UBSan build, with the
# environment of tests/pyqemu/meson.build):
#
#   <build>/pyvenv/bin/python3 tests/pyqemu/test_m0_uart.py \
#       --firmware <build>/pyqemu/machines/cortex_m0_uart_demo.bin \
#       [--pkgdir <build>/pyqemu [--module qemu._qemu_arm]] \
#       [--qemu <build>/qemu-system-arm]
#
# Without --firmware the firmware tests skip; without --pkgdir (or
# PYQEMU_PKGDIR) the machine tests skip; without --qemu T3 skips.  Exit
# 77 when nothing ran.

import argparse
import json
import os
import random
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import traceback

PKGDIR = os.environ.get('PYQEMU_PKGDIR')
MODULE = os.environ.get('PYQEMU_MODULE', 'qemu._qemu_arm')
FIRMWARE = None
QEMU = None
TESTS = os.path.dirname(os.path.abspath(__file__))
SRCROOT = os.path.dirname(os.path.dirname(TESTS))
WHEEL = os.path.join(SRCROOT, 'python', 'wheels',
                     'qemu_qmp-0.0.6-py3-none-any.whl')
for p in (WHEEL, os.path.join(SRCROOT, 'python'), SRCROOT, TESTS):
    if p not in sys.path:
        sys.path.insert(0, p)
sys.dont_write_bytecode = True

# pylint: disable=wrong-import-position
from pyqemu.ir import SchemaError  # noqa: E402
from pyqemu.machines import cortex_m0_demo as m0  # noqa: E402

SANITIZER_REPORTS = ('ERROR: AddressSanitizer', 'ERROR: LeakSanitizer',
                     'runtime error:')
#: the wall-clock bound of one protocol run (T2, T3)
PROTOCOL_BOUND = 30.0
NUM_VECTORS = 16 + 32
READY = b'M0 READY v1'


def _skip_firmware():
    if not FIRMWARE:
        return 'no --firmware (llvm-mc/llvm-objcopy not found at configure)'
    if not os.path.isfile(FIRMWARE):
        return f'{FIRMWARE} is not built'
    return None


def _skip_machine():
    if not PKGDIR:
        return 'PYQEMU_PKGDIR (the <build>/pyqemu directory) is not set'
    if MODULE.split('_qemu_', 1)[-1] != 'arm':
        return 'the board is for the arm target'
    return _skip_firmware()


def _skip_qemu():
    if not QEMU:
        return 'no --qemu (qemu-system-arm is not built)'
    return _skip_firmware()


def _image():
    with open(FIRMWARE, 'rb') as fh:
        return fh.read()


# --- T1 ----------------------------------------------------------------------

def test_vectors():
    """T1: the image's size and vector table."""
    img = _image()
    assert NUM_VECTORS * 4 < len(img) <= 2048, len(img)
    vec = struct.unpack(f'<{NUM_VECTORS}I', img[:NUM_VECTORS * 4])
    assert vec[0] == m0.SRAM_BASE + m0.SRAM_SIZE == 0x2000_4000, \
        hex(vec[0])
    reset, uart, fault = vec[1], vec[16 + m0.UART_IRQ], vec[2]
    for v in (reset, uart, fault):
        # Thumb (bit 0), past the table, inside the image
        assert v & 1 and NUM_VECTORS * 4 <= (v & ~1) < len(img), hex(v)
    assert len({reset, uart, fault}) == 3, (hex(reset), hex(uart))
    others = [v for i, v in enumerate(vec)
              if i not in (0, 1, 16 + m0.UART_IRQ)]
    assert set(others) == {fault}, [hex(v) for v in others]


test_vectors.skip = _skip_firmware


# --- the board IR (pure Python) ----------------------------------------------

def test_board_ir():
    """The board plan: one CPU from the armv7m node, the UART wiring."""
    plan = m0.prepare_machine(chardev='uart')
    assert plan.cpus == m0.CPUS == 1, plan.cpus
    ir = plan.machine
    devs = {d.id: d for d in ir.devices}
    assert sorted(devs) == [m0.ARMV7M_ID, m0.UART_ID], sorted(devs)
    a = devs[m0.ARMV7M_ID]
    assert a.qom_type == 'armv7m' and a.role == 'soc', a
    assert dict(a.props) == {'cpu-type': 'cortex-m0-arm-cpu',
                             'num-irq': 32}, a.props
    assert a.links['memory'].view == m0.VIEW_ID, a.links
    assert a.clock_in['cpuclk'].clock == m0.SYSCLK_ID, a.clock_in
    u = devs[m0.UART_ID]
    assert u.qom_type == 'nrf51_soc.uart' and u.props['chardev'] == 'uart'
    assert (u.mmio[0].base, u.mmio[0].size) == (0x4000_2000, 0x1000)
    (link,) = ir.irq_links
    assert (link.target.device, link.target.line) == (m0.ARMV7M_ID, 2)
    mem = {n.id: (n.kind, n.base, n.size) for n in ir.memory}
    assert mem == {'flash': ('rom', 0, 256 << 10),
                   'sram': ('ram', 0x2000_0000, 16 << 10)}, mem
    assert [c.hz for c in ir.clocks] == [16_000_000]
    # no chardev: the UART has none
    assert 'chardev' not in dict(
        m0.prepare_machine().machine.devices[1].props)
    assert plan.diagnostics == (), plan.diagnostics


def test_board_args():
    """construct()'s argument checks, before the machine is used."""
    # pylint: disable=protected-access
    for bad, exc in (({'path': 'x'}, TypeError), ('pty', TypeError)):
        try:
            m0._check_args(bad, None)
        except exc:
            pass
        else:
            raise AssertionError(f'uart={bad!r} accepted')
    for bad, exc in (('elf', TypeError), ({'target': 'system'}, TypeError),
                     ([{'target': 'rom', 'path': 'x', 'format': 'raw'}],
                      ValueError)):
        try:
            m0._check_args(None, bad)
        except exc:
            pass
        else:
            raise AssertionError(f'firmware={bad!r} accepted')
    chardev, loads = m0._check_args({'kind': 'pty'}, [m0.demo_firmware(
        '/nonexistent/fw.bin')])
    assert chardev == {'kind': 'pty'}, chardev
    assert loads[0].target == 'system' and loads[0].address == 0, loads
    try:
        m0.soc_ir(chardev='')
    except TypeError:
        pass
    else:
        raise AssertionError('an empty chardev id accepted')
    try:
        m0.prepare_machine(chardev=3)
    except (TypeError, SchemaError):
        pass
    else:
        raise AssertionError('a non-str chardev id accepted')


# --- the protocol client (T2, T3) --------------------------------------------

class _Lines:
    """Lines from a connected stream socket, with a global deadline."""

    def __init__(self, sock, deadline):
        self.sock = sock
        self.deadline = deadline
        self.buf = b''
        self.log = []

    def send(self, data):
        self.sock.settimeout(max(0.1, self.deadline - time.monotonic()))
        self.sock.sendall(data)

    def line(self):
        while b'\n' not in self.buf:
            left = self.deadline - time.monotonic()
            assert left > 0, f'timed out; got {self.log!r} + {self.buf!r}'
            self.sock.settimeout(left)
            chunk = self.sock.recv(4096)
            assert chunk, f'EOF after {self.log!r} + {self.buf!r}'
            self.buf += chunk
        line, _, self.buf = self.buf.partition(b'\n')
        self.log.append(line)
        return line


def run_protocol(sock, pings=8, bulk=1024):
    """
    The section 4 exchange over the connected ``sock``; returns the
    replies.  The reset banner may or may not have reached the socket
    (it is dropped while no client is connected), so READY lines are
    skipped until the first PONG.
    """
    rnd = random.Random(506)
    io = _Lines(sock, time.monotonic() + PROTOCOL_BOUND)
    sent = 0
    lines = 0

    def tx(data, nlines=1):
        nonlocal sent, lines
        io.send(data)
        sent += len(data)
        lines += nlines

    tx(b'HELLO\n')
    assert io.line() == READY, io.log
    for k in range(1, pings + 1):
        tok = ''.join(rnd.choice('abcxyz0189-') for _ in range(1 + k))
        tx(f'PING {tok}'.encode() + (b'\r\n' if k == 2 else b'\n'))
        reply = io.line()
        while k == 1 and reply == READY:
            reply = io.line()
        assert reply == f'PONG {tok.upper()} {k}'.encode(), io.log
    payload = bytes(rnd.randrange(256) for _ in range(bulk))
    tx(f'SUM {bulk}\n'.encode() + payload)
    assert io.line() == f'SUM {bulk} {sum(payload) & 0xffff}'.encode(), \
        io.log
    tx(b'FROB 1\n')
    assert io.line() == b'ERR', io.log
    tx(b'PING ' + b'x' * 70 + b'\n')
    assert io.line() == b'ERR', io.log
    tx(b'HELLO\n')
    assert io.line() == READY, io.log
    tx(b'STAT\n')
    want = f'STAT rx={sent} lines={lines} err=2'.encode()
    assert io.line() == want, (io.log, want)
    assert io.buf == b'', io.buf
    return io.log


# --- with the extension ------------------------------------------------------

CHILD_LOCAL = r'''
import json, sys
from pyqemu.board import Machine
from pyqemu.machines import cortex_m0_demo as m0
fw = sys.argv[1]
held = {}
def build(m):
    held['b'] = m0.construct(m, firmware=[m0.demo_firmware(fw)])
m = Machine.local('arm', build, cpus=m0.CPUS)
b = held['b']
c = b.construction
cpu = b.cpu
out = {'cpus': sorted(c.cpus), 'device': type(c.devices['armv7m']).__name__,
       'cpu': [cpu.path, cpu.type, cpu.index],
       'machine_cpus': [x.path for x in m.cpus],
       'reset': [cpu.register(13), cpu.pc],
       'targets': sorted(b.targets), 'uart': b.uart}
cpu.pc = 0x100
m.reset()
out['after_reset'] = [cpu.register(13), cpu.pc]
m.close()
print(json.dumps(out))
'''


def run_child(script, *args, timeout=60):
    env = dict(os.environ)
    env['PYTHONPATH'] = os.pathsep.join([PKGDIR, SRCROOT, TESTS])
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    proc = subprocess.run([sys.executable, '-c', script, *args],
                          env=env, cwd=PKGDIR, check=False, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=timeout)
    assert proc.returncode == 0, (
        f'child exited with {proc.returncode}:\n{proc.stderr}')
    assert not any(r in proc.stderr for r in SANITIZER_REPORTS), (
        f'a sanitizer reported an error:\n{proc.stderr}')
    return json.loads(proc.stdout.splitlines()[-1]), proc.stderr


def test_local_board():
    """The armv7m CPU adopted, reset from the flash's vector table."""
    out, _ = run_child(CHILD_LOCAL, os.path.abspath(FIRMWARE))
    vec = struct.unpack('<2I', _image()[:8])
    assert out['cpus'] == ['armv7m'], out
    assert out['device'] == 'Device', out
    assert out['cpu'] == ['/machine/armv7m/cpu', 'cortex-m0-arm-cpu', 0], out
    assert out['machine_cpus'] == ['/machine/armv7m/cpu'], out
    assert out['reset'] == [vec[0], vec[1] & ~1], (out, vec)
    assert out['after_reset'] == [vec[0], vec[1] & ~1], (out, vec)
    assert out['targets'] == ['system'] and out['uart'] is None, out


test_local_board.skip = _skip_machine


def test_spawn_protocol():
    """T2: the spawned board and the section 4 protocol on its UART."""
    # pylint: disable=import-outside-toplevel
    import pyqemu.board as board
    d = tempfile.mkdtemp(prefix='u506-')
    path = os.path.join(d, 'm0.sock')
    start = time.monotonic()
    try:
        with board.Machine.spawn(
                'arm', 'pyqemu.machines.cortex_m0_demo:build', cpus=m0.CPUS,
                pythonpath=[PKGDIR, SRCROOT, TESTS],
                build_args={'uart': {'kind': 'socket', 'path': path},
                            'firmware': [{'target': 'system',
                                          'path': os.path.abspath(FIRMWARE),
                                          'format': 'raw',
                                          'address': 0}]}) as p:
            info = p.chardevs()
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.connect(info['uart'].unix)
                log = run_protocol(s)
            chardev = p.qmp('qom-get', path=f'/machine/{m0.UART_ID}',
                            property='chardev')
        assert p.exitcode == 0, p.output
        assert not any(r in (p.output or '') for r in SANITIZER_REPORTS), \
            p.output
    finally:
        shutil.rmtree(d, ignore_errors=True)
    took = time.monotonic() - start
    assert sorted(info) == ['uart'], info
    assert chardev == m0.UART_CHARDEV, chardev
    assert took < PROTOCOL_BOUND, took
    print(f'  T2: {len(log)} replies in {took:.1f} s')


test_spawn_protocol.skip = _skip_machine


def test_microbit_protocol():
    """T3: the same firmware on the stock microbit machine."""
    d = tempfile.mkdtemp(prefix='u506-')
    path = os.path.join(d, 'mb.sock')
    start = time.monotonic()
    # pylint: disable-next=consider-using-with
    proc = subprocess.Popen(
        [QEMU, '-M', 'microbit', '-nodefaults', '-display', 'none',
         '-kernel', os.path.abspath(FIRMWARE),
         '-chardev', f'socket,id=s0,path={path},server=on,wait=off',
         '-serial', 'chardev:s0'],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        deadline = time.monotonic() + 10
        while not os.path.exists(path):
            assert proc.poll() is None, proc.stdout.read()
            assert time.monotonic() < deadline, 'no socket'
            time.sleep(0.05)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.connect(path)
            log = run_protocol(s)
    finally:
        proc.kill()
        out = proc.communicate(timeout=10)[0]
        shutil.rmtree(d, ignore_errors=True)
    assert not any(r.encode() in out for r in SANITIZER_REPORTS), out
    took = time.monotonic() - start
    assert took < PROTOCOL_BOUND, took
    print(f'  T3: {len(log)} replies in {took:.1f} s')


test_microbit_protocol.skip = _skip_qemu


def main():
    global PKGDIR, MODULE, FIRMWARE, QEMU  # pylint: disable=global-statement
    parser = argparse.ArgumentParser()
    parser.add_argument('--pkgdir', default=PKGDIR)
    parser.add_argument('--module', default=MODULE)
    parser.add_argument('--firmware', default=None)
    parser.add_argument('--qemu', default=None)
    parser.add_argument('-k', dest='only', default=None)
    args = parser.parse_args()
    PKGDIR, MODULE = args.pkgdir, args.module
    FIRMWARE, QEMU = args.firmware, args.qemu
    failed = ran = 0
    for name, fn in sorted(globals().items()):
        if not name.startswith('test_') or not callable(fn):
            continue
        if args.only and args.only not in name:
            continue
        skip = getattr(fn, 'skip', None)
        reason = skip() if skip is not None else None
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
