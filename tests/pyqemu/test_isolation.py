#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# Two-machine isolation under the D1 model (pyqemu U35).
#
# D1 runs one machine per OS process.  This test starts two stock
# qemu-system-arm -M virt machines through pyqemu.MachineProcess and
# proves through behaviour, not object identity, that no state crosses
# between them:
#
# - distinct PIDs, both children of the coordinator;
# - no shared file descriptions: the open fds of the two children are
#   compared with kcmp(2) where available, and their socket and pipe
#   inodes and private files must be disjoint;
# - independent runstate: stop/cont on one leaves the other unchanged;
# - independent virtual clocks: the PL031 RTC follows the virtual clock
#   (-rtc clock=vm); under TCG it advances only in the machine that runs,
#   and under the qtest accelerator a clock_step in one machine moves
#   only that machine's clock and RTC;
# - independent guest-visible state: the CPU's PC (info registers) and
#   guest RAM written in one machine (qtest writel) read back over HMP
#   (xp) unchanged in the other;
# - clean teardown: both exit 0, no process and no temporary directory
#   is left, and the coordinator never loaded qemu._qemu_<target>.
#
# It also logs the process-boundary cost: launch latency and the
# children's VmRSS/VmHWM.  There is no threshold on them.
#
# The coordinator is pure Python: it imports pyqemu from the source tree
# and the async qemu.qmp client, never the qemu._qemu_<target> extension.
#
# Usage: test_isolation.py --binary <qemu-system-arm> [unittest args]
#    or: PYQEMU_TEST_BINARY=<qemu-system-arm> python3 -m pytest <this file>
# Needs qemu.qmp (installed in the build's pyvenv) and a POSIX host with
# /proc.  Exits 77 (skip) when no binary is given, qemu.qmp is missing
# or the host is not POSIX.

import argparse
import ctypes
import os
import platform
import re
import shutil
import socket
import sys
import tempfile
import time
import unittest

sys.dont_write_bytecode = True
SRCDIR = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.realpath(__file__))))
sys.path[:0] = [SRCDIR, os.path.join(SRCDIR, 'python')]

# pylint: disable=wrong-import-position
try:
    from pyqemu import MachineError, MachineProcess
    from pyqemu.process import supports_exit_with_parent
    IMPORT_ERROR = None
except ImportError as exc:  # qemu.qmp is not installed
    IMPORT_ERROR = exc

BINARY = os.environ.get('PYQEMU_TEST_BINARY')
POSIX = os.name == 'posix' and os.path.isdir('/proc/self')
TMPDIR = None

# The PL031 of virt follows the virtual clock from a fixed base, so its
# count is BASE + virtual seconds.
RTC_BASE = 946684800  # 2000-01-01T00:00:00Z
RTC_ADDR = 0x09010000  # virt PL031, RTCDR at offset 0
# Guest RAM above the DTB that virt places at the RAM base (0x40000000).
RAM_ADDR = 0x44000000  # 64 MiB into the default 128 MiB
MACHINE = ['-M', 'virt', '-nodefaults',
           '-rtc', 'base=2000-01-01T00:00:00,clock=vm']

# kcmp(2) syscall numbers; KCMP_FILE compares two file descriptions.
KCMP_NR = {'x86_64': 312, 'aarch64': 272, 'riscv64': 272,
           'loongarch64': 272}
KCMP_FILE = 0


def skip_reason():
    """Why the whole file must be skipped, or None."""
    if not POSIX:
        return 'needs a POSIX host with /proc'
    if IMPORT_ERROR is not None:
        return f'cannot import the coordinator: {IMPORT_ERROR}'
    if not BINARY:
        return 'no --binary / PYQEMU_TEST_BINARY'
    return None


def setUpModule():  # pylint: disable=invalid-name
    # Every machine's temporary directory goes here, so that the tests
    # can check that none is left behind.
    global TMPDIR  # pylint: disable=global-statement
    if skip_reason() is None:
        TMPDIR = tempfile.mkdtemp(prefix='pyqemu-u35-test-')
        tempfile.tempdir = TMPDIR


def tearDownModule():  # pylint: disable=invalid-name
    if TMPDIR is not None:
        tempfile.tempdir = None
        os.rmdir(TMPDIR)


def log(msg):
    print(msg, file=sys.stderr, flush=True)


def proc_stat(pid):
    """Return (state, ppid) of pid, or None if it no longer exists."""
    try:
        with open(f'/proc/{pid}/stat', encoding='ascii') as f:
            fields = f.read().rsplit(')', 1)[1].split()
    except (FileNotFoundError, ProcessLookupError):
        return None
    return fields[0], int(fields[1])


def children():
    """PIDs whose parent is this process."""
    me = os.getpid()
    pids = []
    for entry in os.listdir('/proc'):
        if entry.isdigit():
            stat = proc_stat(int(entry))
            if stat is not None and stat[1] == me:
                pids.append(int(entry))
    return pids


def proc_memory(pid):
    """Return VmRSS and VmHWM of pid in kB."""
    mem = {}
    with open(f'/proc/{pid}/status', encoding='ascii') as f:
        for line in f:
            key, _, value = line.partition(':')
            if key in ('VmRSS', 'VmHWM'):
                mem[key] = int(value.split()[0])
    return mem


def open_fds(pid):
    """Map each open fd of pid to its /proc link target."""
    fds = {}
    path = f'/proc/{pid}/fd'
    for entry in os.listdir(path):
        try:
            fds[int(entry)] = os.readlink(os.path.join(path, entry))
        except FileNotFoundError:  # closed meanwhile
            pass
    return fds


def kernel_objects(fds):
    """The socket and pipe inodes among fd targets."""
    return {t for t in fds.values() if t.startswith(('socket:', 'pipe:'))}


def kcmp_function():
    """Return kcmp(pid1, pid2, fd1, fd2) -> 0 if same description, or None."""
    nr = KCMP_NR.get(platform.machine()) if sys.platform == 'linux' else None
    if nr is None:
        return None
    libc = ctypes.CDLL(None, use_errno=True)
    lng = ctypes.c_long

    def kcmp(pid1, pid2, fd1, fd2):
        ret = libc.syscall(lng(nr), lng(pid1), lng(pid2), lng(KCMP_FILE),
                           lng(fd1), lng(fd2))
        if ret < 0:
            err = ctypes.get_errno()
            raise OSError(err, os.strerror(err))
        return ret

    fd = os.open(os.devnull, os.O_RDONLY)
    try:
        if kcmp(os.getpid(), os.getpid(), fd, fd) != 0:
            raise OSError(0, 'self-comparison did not match')
    except OSError as exc:
        log(f'kcmp unavailable: {exc}')
        return None
    finally:
        os.close(fd)
    return kcmp


def hmp_word(machine, addr):
    """Read one 32-bit word of guest physical memory over HMP xp."""
    out = machine.hmp(f'xp /1wx {addr:#x}')
    m = re.search(r':\s*0x([0-9a-f]+)', out)
    if m is None:
        raise AssertionError(f'{machine.name}: unexpected xp output {out!r}')
    return int(m.group(1), 16)


def rtc(machine):
    return hmp_word(machine, RTC_ADDR)


def guest_pc(machine):
    out = machine.hmp('info registers')
    m = re.search(r'R15=([0-9a-f]{8})', out)
    if m is None:
        raise AssertionError(f'{machine.name}: no PC in {out!r}')
    return int(m.group(1), 16)


def status(machine):
    return machine.command('query-status')['status']


class QTest:
    """The qtest protocol endpoint of one machine (QEMU connects to it)."""

    def __init__(self, path):
        self.path = path
        self._listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._listener.bind(path)
        self._listener.listen(1)
        self._sock = None
        self._file = None

    def accept(self, timeout=30):
        self._listener.settimeout(timeout)
        self._sock, _ = self._listener.accept()
        self._sock.settimeout(timeout)
        self._file = self._sock.makefile('rw', encoding='ascii', newline='\n')

    def cmd(self, line):
        self._file.write(line + '\n')
        self._file.flush()
        reply = self._file.readline().split()
        if not reply:
            raise AssertionError(f'qtest {line!r}: connection closed')
        return reply

    def clock(self):
        """The virtual clock in ns; clock_set never moves it backwards."""
        return int(self.cmd('clock_set 0')[1])

    def clock_step(self, ns):
        reply = self.cmd(f'clock_step {ns}')
        if reply[0] != 'OK':
            raise AssertionError(f'clock_step {ns}: {reply}')
        return int(reply[1])

    def writel(self, addr, value):
        reply = self.cmd(f'writel {addr:#x} {value:#x}')
        if reply != ['OK']:
            raise AssertionError(f'writel: {reply}')

    def close(self):
        for obj in (self._file, self._sock, self._listener):
            if obj is not None:
                obj.close()
        if os.path.exists(self.path):
            os.unlink(self.path)


class IsolationTest(unittest.TestCase):
    # pylint: disable=missing-function-docstring

    def setUp(self):
        reason = skip_reason()
        if reason:
            self.skipTest(reason)
        self.machines = []
        self.qtests = []
        self.scratch = tempfile.mkdtemp(prefix='scratch-', dir=TMPDIR)

    def tearDown(self):
        for machine in self.machines:
            try:
                machine.stop()
            except MachineError:
                pass
        for qtest in self.qtests:
            qtest.close()
        shutil.rmtree(self.scratch)
        self.assertEqual(children(), [], 'processes left behind')
        self.assertEqual(os.listdir(TMPDIR), [], 'temporary files left')
        self.assertEqual([m for m in sys.modules
                          if m.startswith('qemu._qemu_')], [])

    def machine(self, args, name):
        machine = MachineProcess(BINARY, args + ['-name', name], name=name)
        self.machines.append(machine)
        return machine

    def start(self, machine):
        """Start machine and return its launch latency in seconds."""
        begin = time.monotonic()
        machine.start()
        return time.monotonic() - begin

    def wait_rtc(self, machine, minimum, timeout=30):
        deadline = time.monotonic() + timeout
        value = rtc(machine)
        while value < minimum and time.monotonic() < deadline:
            time.sleep(0.1)
            value = rtc(machine)
        self.assertGreaterEqual(value, minimum,
                                f'{machine.name}: RTC did not advance')
        return value

    def check_processes(self, a, b):
        me = os.getpid()
        log(f'pids: coordinator={me} {a.name}={a.pid} {b.name}={b.pid}')
        self.assertNotEqual(a.pid, b.pid)
        self.assertNotIn(me, (a.pid, b.pid))
        self.assertEqual(proc_stat(a.pid)[1], me)
        self.assertEqual(proc_stat(b.pid)[1], me)
        self.assertEqual(a.command('query-name'), {'name': a.name})
        self.assertEqual(b.command('query-name'), {'name': b.name})

    def check_fds(self, a, b):
        fa, fb, mine = open_fds(a.pid), open_fds(b.pid), open_fds(os.getpid())
        oa, ob, om = kernel_objects(fa), kernel_objects(fb), \
            kernel_objects(mine)
        log(f'fds: {a.name}={len(fa)} ({len(oa)} sockets/pipes) '
            f'{b.name}={len(fb)} ({len(ob)} sockets/pipes)')
        # Each child has its own QMP socket, and no socket or pipe is
        # held by both or by the coordinator.
        self.assertTrue(oa and ob)
        self.assertEqual(oa & ob, set())
        self.assertEqual(oa & om, set())
        self.assertEqual(ob & om, set())
        # The private files of a machine are in its own directory only.
        for fds, own, other in ((fa, a, b), (fb, b, a)):
            files = [t for t in fds.values() if t.startswith(TMPDIR)]
            self.assertTrue(files, f'{own.name}: no private file open')
            for target in files:
                rel = os.path.relpath(target, TMPDIR)
                self.assertTrue(rel.startswith(f'pyqemu-{own.name}-'), target)
                self.assertFalse(rel.startswith(f'pyqemu-{other.name}-'),
                                 target)
        kcmp = kcmp_function()
        if kcmp is None:
            log('kcmp: skipped (not available); inode checks only')
            return
        # Positive control: the comparison works across the children.
        self.assertEqual(kcmp(a.pid, a.pid, min(fa), min(fa)), 0)
        shared = [(x, y) for x in fa for y in fb
                  if kcmp(a.pid, b.pid, x, y) == 0]
        log(f'kcmp: {len(fa) * len(fb)} fd pairs compared, '
            f'{len(shared)} shared')
        self.assertEqual(shared, [], 'file descriptions shared')

    def report_cost(self, latency, machines):
        for machine in machines:
            mem = proc_memory(machine.pid)
            log(f'cost: {machine.name} launch={latency[machine.name]:.3f} s '
                f'VmRSS={mem["VmRSS"]} kB VmHWM={mem["VmHWM"]} kB')
        log(f'cost: coordinator VmRSS={proc_memory(os.getpid())["VmRSS"]} kB')

    def check_exit(self, a, b):
        self.assertEqual(a.stop(), 0)
        self.assertEqual(b.stop(), 0)
        log(f'exit: {a.name}={a.exitcode} {b.name}={b.exitcode}')
        for machine in (a, b):
            for report in ('Sanitizer', 'runtime error:'):
                self.assertNotIn(report, machine.output or '', machine.name)
        self.assertIsNone(proc_stat(a.pid))
        self.assertIsNone(proc_stat(b.pid))

    def test_tcg_pair(self):
        # Both machines start paused (-S) under TCG.  Run one at a time:
        # its runstate, virtual clock (the RTC) and CPU state move, the
        # other's stay where they are.
        begin = time.monotonic()
        probe = supports_exit_with_parent(BINARY, 30)
        log(f'cost: -help probe {time.monotonic() - begin:.3f} s '
            f'(exit-with-parent={probe}), included in each launch')
        a = self.machine(MACHINE + ['-S'], 'u35-tcg-a')
        b = self.machine(MACHINE + ['-S'], 'u35-tcg-b')
        latency = {a.name: self.start(a), b.name: self.start(b)}
        self.check_processes(a, b)
        self.check_fds(a, b)

        self.assertEqual((status(a), status(b)), ('prelaunch', 'prelaunch'))
        self.assertEqual((rtc(a), rtc(b)), (RTC_BASE, RTC_BASE))
        reset_pc = guest_pc(a)
        self.assertEqual(guest_pc(b), reset_pc)
        log(f'reset: pc={reset_pc:#x} rtc={RTC_BASE}')

        # Run only a.
        self.assertEqual(a.command('cont'), {})
        ra = self.wait_rtc(a, RTC_BASE + 2)
        self.assertEqual(status(b), 'prelaunch')
        self.assertEqual(rtc(b), RTC_BASE)
        self.assertEqual(guest_pc(b), reset_pc)
        self.assertEqual(a.command('stop'), {})
        ra, pa = rtc(a), guest_pc(a)
        log(f'a ran: a rtc={ra} pc={pa:#x}; b rtc={rtc(b)} '
            f'pc={guest_pc(b):#x} {status(b)}')
        self.assertEqual(status(a), 'paused')
        self.assertNotEqual(pa, reset_pc)

        # Run only b, with a paused.
        self.assertEqual(b.command('cont'), {})
        rb = self.wait_rtc(b, RTC_BASE + 2)
        self.assertEqual(status(a), 'paused')
        self.assertEqual(rtc(a), ra)
        self.assertEqual(guest_pc(a), pa)
        self.assertEqual(b.command('stop'), {})
        rb, pb = rtc(b), guest_pc(b)
        log(f'b ran: b rtc={rb} pc={pb:#x}; a rtc={rtc(a)} pc={pa:#x}')
        self.assertNotEqual(pb, reset_pc)
        self.assertEqual((status(a), status(b)), ('paused', 'paused'))

        self.report_cost(latency, (a, b))
        self.check_exit(a, b)

    def test_qtest_pair(self):
        # Under the qtest accelerator the virtual clock moves only on
        # clock_step, so its isolation is exact.  Each machine connects
        # to its own qtest socket.
        qa = QTest(os.path.join(self.scratch, 'a.qtest'))
        qb = QTest(os.path.join(self.scratch, 'b.qtest'))
        self.qtests += [qa, qb]
        args = MACHINE + ['-accel', 'qtest']
        a = self.machine(args + ['-qtest', f'unix:{qa.path}'], 'u35-qt-a')
        b = self.machine(args + ['-qtest', f'unix:{qb.path}'], 'u35-qt-b')
        latency = {a.name: self.start(a), b.name: self.start(b)}
        qa.accept()
        qb.accept()
        self.check_processes(a, b)
        self.check_fds(a, b)

        self.assertEqual((status(a), status(b)), ('running', 'running'))
        self.assertEqual((qa.clock(), qb.clock()), (0, 0))
        self.assertEqual((rtc(a), rtc(b)), (RTC_BASE, RTC_BASE))

        # Virtual clocks.
        self.assertEqual(qa.clock_step(5_000_000_000), 5_000_000_000)
        self.assertEqual(qb.clock(), 0)
        self.assertEqual((rtc(a), rtc(b)), (RTC_BASE + 5, RTC_BASE))
        self.assertEqual(qb.clock_step(2_000_000_000), 2_000_000_000)
        self.assertEqual(qa.clock(), 5_000_000_000)
        self.assertEqual((rtc(a), rtc(b)), (RTC_BASE + 5, RTC_BASE + 2))

        # Guest RAM.
        self.assertEqual((hmp_word(a, RAM_ADDR), hmp_word(b, RAM_ADDR)),
                         (0, 0))
        qa.writel(RAM_ADDR, 0xdeadbeef)
        qb.writel(RAM_ADDR + 4, 0x12345678)
        words = [(hmp_word(m, RAM_ADDR), hmp_word(m, RAM_ADDR + 4))
                 for m in (a, b)]
        log(f'guest RAM at {RAM_ADDR:#x}: a={words[0]} b={words[1]}')
        self.assertEqual(words, [(0xdeadbeef, 0), (0, 0x12345678)])

        # Runstate: stopping a leaves b and its clock alone.
        self.assertEqual(a.command('stop'), {})
        self.assertEqual((status(a), status(b)), ('paused', 'running'))
        self.assertEqual(qb.clock_step(1_000_000_000), 3_000_000_000)
        self.assertEqual(qa.clock(), 5_000_000_000)
        self.assertEqual(a.command('cont'), {})
        self.assertEqual(b.command('stop'), {})
        self.assertEqual((status(a), status(b)), ('running', 'paused'))
        log(f'clocks: a={qa.clock()} b={qb.clock()} ns; '
            f'rtc a={rtc(a)} b={rtc(b)}')

        self.report_cost(latency, (a, b))
        self.check_exit(a, b)


def main():
    global BINARY  # pylint: disable=global-statement
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument('--binary')
    args, rest = parser.parse_known_args()
    BINARY = args.binary or BINARY
    reason = skip_reason()
    if reason:
        print(f'SKIP: {reason}')
        return 77
    prog = unittest.main(argv=[sys.argv[0], '-v'] + rest, exit=False)
    return 0 if prog.result.wasSuccessful() else 1


if __name__ == '__main__':
    sys.exit(main())
