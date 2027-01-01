#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# T5 of the Cortex-M0 UART link (qemu:D95 C5/C8, U507;
# .agents/knowledge/patterns/cortex-m0-uart-link.md section 8): the M0
# demo board and the STM32MP157C-DK2, two spawned pyqemu children,
# talking over a UART link without Linux.
#
# - the M0 child: pyqemu.machines.cortex_m0_demo:build with the demo
#   firmware (the pyqemu-m0-uart-demo image, the protocol server) and its
#   UART on a Unix socket-server chardev;
# - the DK2 child: pyqemu.machines.stm32mp157c_dk2:build with the direct
#   boot (D69/D78) of the pyqemu-m0uart-blob image (the protocol client,
#   pyqemu/machines/stm32mp1_m0uart_blob.S) as its kernel, its console
#   (UART4) and its UART7 (uarts=, U507) on Unix socket-server chardevs;
# - the link: the test-local L-A pump of D95 C4 (the fallback that needs
#   no coordinator): a host thread per direction relaying bytes between
#   client connections to the two UART sockets, counting the DK2 -> M0
#   bytes;
# - the pass condition: "T5-PASS" on the DK2 console within T5_BOUND
#   seconds, and the "T5 STAT rx=.. lines=.. err=.." line the blob copied
#   from the M0 agreeing with what the pump relayed (the M0's counters
#   recomputed from the relayed bytes: HELLO retries and a HELLO cut by
#   the link coming up included);
# - the blob's failure path: the DK2 alone, a host stand-in on its UART7
#   answering HELLO and then a wrong PONG, "T5-FAIL 1 PONG WRONG 1" on
#   the console.
#
# build() reads the SVD from the default user input cache (load_svd()),
# so T5 needs the pinned ST SVD there; the synthetic SVD
# (stm32mp157_synth.py) has neither USART4 nor USART7, so it cannot run
# T5, and the test skips (77) without the pinned one.  Run, with the
# build tree's pyvenv:
#
#   <build>/pyvenv/bin/python3 tests/pyqemu/test_stm32mp157c_m0uart.py \
#       --pkgdir <build>/pyqemu [--module qemu._qemu_arm] \
#       --firmware <build>/pyqemu/machines/cortex_m0_uart_demo.bin \
#       --blob <build>/pyqemu/machines/stm32mp1_m0uart_blob.bin \
#       [--log <file>]
#
# --log (or PYQEMU_T5_LOG) writes the DK2 console and the relayed bytes
# there.  Without --pkgdir (or PYQEMU_PKGDIR), --firmware or --blob the
# test skips; exit 77 when nothing ran.

import argparse
import dataclasses
import os
import re
import shutil
import socket
import sys
import tempfile
import threading
import time
import traceback

PKGDIR = os.environ.get('PYQEMU_PKGDIR')
MODULE = os.environ.get('PYQEMU_MODULE', 'qemu._qemu_arm')
FIRMWARE = BLOB = None
LOG = os.environ.get('PYQEMU_T5_LOG')
TESTS = os.path.dirname(os.path.abspath(__file__))
SRCROOT = os.path.dirname(os.path.dirname(TESTS))
WHEEL = os.path.join(SRCROOT, 'python', 'wheels',
                     'qemu_qmp-0.0.6-py3-none-any.whl')
for p in (WHEEL, os.path.join(SRCROOT, 'python'), SRCROOT, TESTS):
    if p not in sys.path:
        sys.path.insert(0, p)
sys.dont_write_bytecode = True

# pylint: disable=wrong-import-position
from pyqemu import dts  # noqa: E402
from pyqemu.ir import DirectBoot, ProvenanceError  # noqa: E402
from pyqemu.machines import cortex_m0_demo as m0  # noqa: E402
from pyqemu.machines import stm32mp157c_dk2 as dk2  # noqa: E402

SANITIZER_REPORTS = ('ERROR: AddressSanitizer', 'ERROR: LeakSanitizer',
                     'runtime error:')
#: the wall-clock bound of the two-instance run (D95 W2: < 90 s)
T5_BOUND = 90.0
PASS, FAIL = b'T5-PASS\n', b'T5-FAIL'
#: the blob's SUM payload: (37 * i + 11) & 0xff, i = 0..255
PAYLOAD = bytes((37 * i + 11) & 0xff for i in range(256))
M0_LINE_MAX = 64


def _skip():
    if not PKGDIR:
        return 'PYQEMU_PKGDIR (the <build>/pyqemu directory) is not set'
    if MODULE.split('_qemu_', 1)[-1] != 'arm':
        return 'both boards are for the arm target'
    for what, path in (('--firmware', FIRMWARE), ('--blob', BLOB)):
        if not path:
            return f'no {what} (llvm-mc/llvm-objcopy not found at configure)'
        if not os.path.isfile(path):
            return f'{path} is not built'
    try:
        dk2.load_svd()
    except ProvenanceError as e:
        return ('build() needs the pinned ST SVD in the default user '
                f'cache; the synthetic SVD has no USART4/USART7 ({e})')
    return None


def m0_counters(data):
    """
    The M0 demo's STAT counters (rx, lines, err) after it took ``data``
    (pyqemu/machines/cortex_m0_uart_demo.S: rx every byte, lines every
    "\\n" outside a SUM payload, err every ERR reply).
    """
    lines = err = left = 0
    line = b''
    long = False
    for b in data:
        if left:
            left -= 1
            continue
        if b == 0x0D:
            continue
        if b != 0x0A:
            if len(line) < M0_LINE_MAX:
                line += bytes((b,))
            else:
                long = True
            continue
        lines += 1
        ok = not long and (line in (b'HELLO', b'STAT') or
                           (len(line) >= 6 and line.startswith(b'PING ')))
        if not ok and not long and len(line) >= 5 and \
                line.startswith(b'SUM ') and len(line) - 4 <= 9 and \
                line[4:].isdigit():
            ok, left = True, int(line[4:])
        if not ok:
            err += 1
        line, long = b'', False
    return len(data), lines, err


def _check_m0_counters():
    """The host model of the M0's STAT counters on known streams (the
    payload's "\n" is not a line; the empty line after it is an ERR, as
    are a HELLO cut short and an overlong line)."""
    assert m0_counters(b'HELLO\nPING a\r\nSUM 3\nx\ny\nFROB\nSTAT\n') == \
        (34, 6, 2)
    assert m0_counters(b'LO\nHELLO\n' + b'P' * 70 + b'\nSUM 0\n') == \
        (86, 4, 2)


class _Pump:
    """The L-A test pump: one thread per direction between two
    connected stream sockets, recording what it relays."""

    def __init__(self, m0_sock, dk2_sock):
        self.socks = (m0_sock, dk2_sock)
        self.to_m0 = bytearray()
        self.to_dk2 = bytearray()
        self.lock = threading.Lock()
        self.threads = [
            threading.Thread(target=self._relay,
                             args=(dk2_sock, m0_sock, self.to_m0),
                             daemon=True),
            threading.Thread(target=self._relay,
                             args=(m0_sock, dk2_sock, self.to_dk2),
                             daemon=True)]
        for t in self.threads:
            t.start()

    def _relay(self, src, dst, log):
        try:
            while True:
                data = src.recv(4096)
                if not data:
                    return
                with self.lock:
                    log += data
                dst.sendall(data)
        except OSError:
            return

    def close(self):
        for s in self.socks:
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            s.close()
        for t in self.threads:
            t.join(5)

    def snapshot(self):
        with self.lock:
            return bytes(self.to_m0), bytes(self.to_dk2)


def _connect(path, deadline):
    while True:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            s.connect(path)
            return s
        except OSError:
            s.close()
            assert time.monotonic() < deadline, f'no socket {path}'
            time.sleep(0.05)


def _dtb(path):
    """A small board DTB the direct boot patches (the blob ignores it)."""
    def u32(*v):
        return b''.join(x.to_bytes(4, 'big') for x in v)
    node = dts.FdtNode
    root = node('', '/', {
        '#address-cells': u32(1), '#size-cells': u32(1),
        'model': b'STM32MP157C-DK2 T5\x00',
        'compatible': b'st,stm32mp157c-dk2\x00st,stm32mp157\x00'}, (
            node('chosen', '/chosen', {}, ()),
            node(f'memory@{dk2.DDR_BASE:x}', f'/memory@{dk2.DDR_BASE:x}', {
                'device_type': b'memory\x00',
                'reg': u32(dk2.DDR_BASE, 0x1000)}, ())))
    with open(path, 'wb') as fh:
        fh.write(dts.write_fdt(dts.FdtTree(root)))


def _write_log(console, to_m0, to_dk2, took):
    if not LOG:
        return
    with open(LOG, 'w', encoding='utf-8') as fh:
        fh.write(f'# T5 (U507): {took:.1f} s\n# DK2 console:\n')
        fh.write(console.decode(errors='replace'))
        fh.write(f'\n# DK2 -> M0 ({len(to_m0)} bytes): {to_m0!r}\n')
        fh.write(f'# M0 -> DK2 ({len(to_dk2)} bytes): {to_dk2!r}\n')


def test_t5():
    """T5: the M0 and DK2 children over the L-A pump, T5-PASS."""
    # pylint: disable=import-outside-toplevel,too-many-locals
    import pyqemu.board as board
    _check_m0_counters()
    start = time.monotonic()
    deadline = start + T5_BOUND
    d = tempfile.mkdtemp(prefix='u507-t5-')
    os.chmod(d, 0o700)
    dtb = os.path.join(d, 't5.dtb')
    _dtb(dtb)
    direct = dataclasses.asdict(DirectBoot(os.path.abspath(BLOB), None, dtb))
    console = b''
    pump = con = None
    try:
        with board.Machine.spawn(
                'arm', 'pyqemu.machines.cortex_m0_demo:build', cpus=m0.CPUS,
                pythonpath=[PKGDIR, SRCROOT, TESTS],
                build_args={'uart': {'kind': 'socket',
                                     'path': os.path.join(d, 'm0.sock')},
                            'firmware': [{'target': 'system',
                                          'path': os.path.abspath(FIRMWARE),
                                          'format': 'raw',
                                          'address': 0}]}) as pm, \
                board.Machine.spawn(
                    'arm', 'pyqemu.machines.stm32mp157c_dk2:build', cpus=2,
                    pythonpath=[PKGDIR, SRCROOT, TESTS],
                    build_args={
                        'direct': direct,
                        'console': {'kind': 'socket',
                                    'path': os.path.join(d, 'con.sock')},
                        'uarts': {'UART7': {
                            'kind': 'socket',
                            'path': os.path.join(d, 'uart7.sock')}}}) as pd:
            m0_info, dk2_info = pm.chardevs(), pd.chardevs()
            assert sorted(dk2_info) == ['console', 'uart7'], dk2_info
            con = _connect(dk2_info['console'].unix, deadline)
            pump = _Pump(_connect(m0_info['uart'].unix, deadline),
                         _connect(dk2_info['uart7'].unix, deadline))
            while PASS not in console and FAIL not in console:
                left = deadline - time.monotonic()
                assert left > 0, f'no T5 marker; console {console!r}, ' \
                    f'relayed {pump.snapshot()!r}'
                con.settimeout(left)
                chunk = con.recv(4096)
                assert chunk, f'console EOF after {console!r}'
                console += chunk
            if FAIL in console:
                # the rest of the FAIL line
                con.settimeout(2)
                try:
                    while not console.endswith(b'\n'):
                        chunk = con.recv(4096)
                        if not chunk:
                            break
                        console += chunk
                except OSError:
                    pass
            to_m0, to_dk2 = pump.snapshot()
        assert pm.exitcode == 0 and pd.exitcode == 0, (pm.output, pd.output)
        for out in (pm.output, pd.output):
            assert not any(r in (out or '') for r in SANITIZER_REPORTS), out
    finally:
        if pump is not None:
            pump.close()
        if con is not None:
            con.close()
        took = time.monotonic() - start
        if pump is not None:
            _write_log(console, *pump.snapshot(), took)
        shutil.rmtree(d, ignore_errors=True)
    print(f'  T5: {took:.1f} s; console {console!r}')
    assert FAIL not in console and PASS in console, console
    assert took < T5_BOUND, took
    stat = re.search(rb'T5 STAT rx=(\d+) lines=(\d+) err=(\d+)\n', console)
    assert stat, console
    got = tuple(int(x) for x in stat.groups())
    assert got == m0_counters(to_m0), (got, m0_counters(to_m0), to_m0)
    # the exchange as relayed: the client's lines reached the M0 and
    # its replies the DK2
    for want in (b'PING t5-a\n', b'PING xyz9\n', b'SUM 256\n' + PAYLOAD,
                 b'STAT\n'):
        assert want in to_m0, (want, to_m0)
    for want in (b'M0 READY v1\n', b'PONG T5-A 1\n', b'PONG XYZ9 2\n',
                 b'SUM 256 32640\n', b'STAT rx='):
        assert want in to_dk2, (want, to_dk2)


test_t5.skip = _skip


def test_t5_fail():
    """The blob's failure marker: a wrong PONG from a host stand-in."""
    # pylint: disable=import-outside-toplevel
    import pyqemu.board as board
    start = time.monotonic()
    deadline = start + T5_BOUND
    d = tempfile.mkdtemp(prefix='u507-t5f-')
    os.chmod(d, 0o700)
    dtb = os.path.join(d, 't5.dtb')
    _dtb(dtb)
    direct = dataclasses.asdict(DirectBoot(os.path.abspath(BLOB), None, dtb))
    console = b''
    try:
        with board.Machine.spawn(
                'arm', 'pyqemu.machines.stm32mp157c_dk2:build', cpus=2,
                pythonpath=[PKGDIR, SRCROOT, TESTS],
                build_args={
                    'direct': direct,
                    'console': {'kind': 'socket',
                                'path': os.path.join(d, 'con.sock')},
                    'uarts': {'UART7': {
                        'kind': 'socket',
                        'path': os.path.join(d, 'uart7.sock')}}}) as pd:
            info = pd.chardevs()
            with _connect(info['console'].unix, deadline) as con, \
                    _connect(info['uart7'].unix, deadline) as u7:
                got = b''
                for reply in (b'M0 READY v1\n', b'PONG WRONG 1\n'):
                    while b'\n' not in got:
                        u7.settimeout(max(0.1, deadline - time.monotonic()))
                        chunk = u7.recv(4096)
                        assert chunk, got
                        got += chunk
                    _line, _, got = got.partition(b'\n')
                    u7.sendall(reply)
                while not re.search(rb'T5-FAIL .*\n', console):
                    con.settimeout(max(0.1, deadline - time.monotonic()))
                    chunk = con.recv(4096)
                    assert chunk, console
                    console += chunk
        assert pd.exitcode == 0, pd.output
    finally:
        shutil.rmtree(d, ignore_errors=True)
    assert b'T5-FAIL 1 PONG WRONG 1\n' in console and PASS not in console, \
        console


test_t5_fail.skip = _skip


def main():
    # pylint: disable-next=global-statement
    global PKGDIR, MODULE, FIRMWARE, BLOB, LOG
    parser = argparse.ArgumentParser()
    parser.add_argument('--pkgdir', default=PKGDIR)
    parser.add_argument('--module', default=MODULE)
    parser.add_argument('--firmware', default=None)
    parser.add_argument('--blob', default=None)
    parser.add_argument('--log', default=LOG)
    args = parser.parse_args()
    PKGDIR, MODULE = args.pkgdir, args.module
    FIRMWARE, BLOB, LOG = args.firmware, args.blob, args.log
    failed = ran = 0
    for name, fn in sorted(globals().items()):
        if not name.startswith('test_') or not callable(fn):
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
