#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# Subprocess isolation and QMP control of two machines (pyqemu U34).
#
# Starts two stock qemu-system-arm machines through pyqemu.MachineProcess,
# each in its own process with its own QMP socket, exchanges commands
# with both, and stops them.  The failure cases cover an invalid launch,
# a launch that never greets, a machine that dies, hangs or exits while
# being stopped, a coordinator that dies without stopping its machine,
# a worker-thread start and a coordinator that has loaded the extension.
# Every case checks that no process and no temporary directory is left
# behind.
#
# The coordinator is pure Python: it imports pyqemu from the source tree
# and qemu.machine/qemu.qmp, never the qemu._qemu_<target> extension.
#
# Usage: test_subprocess.py --binary <qemu-system-arm> [unittest args]
#    or: PYQEMU_TEST_BINARY=<qemu-system-arm> python3 -m pytest <this file>
# Needs qemu.qmp (installed in the build's pyvenv) and a POSIX host with
# /proc for the orphan checks.  Exits 77 (skip) when no binary is given,
# qemu.qmp is missing or the host is not POSIX.

import argparse
import itertools
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import types
import unittest
from unittest import mock

sys.dont_write_bytecode = True
SRCDIR = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.realpath(__file__))))
SYS_PATH = [SRCDIR, os.path.join(SRCDIR, 'python')]
sys.path[:0] = SYS_PATH

# pylint: disable=wrong-import-position
try:
    from pyqemu import (CommandError, ExtensionLoadedError, LaunchError,
                        MachineError, MachineExited, MachineProcess)
    from pyqemu.process import EXIT_WITH_PARENT, _QMPMachine
    IMPORT_ERROR = None
except ImportError as exc:  # qemu.qmp is not installed
    IMPORT_ERROR = exc
    EXIT_WITH_PARENT = False

BINARY = os.environ.get('PYQEMU_TEST_BINARY')
MACHINE = ['-M', 'virt', '-nodefaults']
POSIX = os.name == 'posix' and os.path.isdir('/proc/self')
TMPDIR = None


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
        TMPDIR = tempfile.mkdtemp(prefix='pyqemu-u34-test-')
        tempfile.tempdir = TMPDIR


def tearDownModule():  # pylint: disable=invalid-name
    if TMPDIR is not None:
        tempfile.tempdir = None
        os.rmdir(TMPDIR)


def proc_stat(pid):
    """Return (state, ppid) of pid, or None if it no longer exists."""
    try:
        with open(f'/proc/{pid}/stat', encoding='ascii') as f:
            fields = f.read().rsplit(')', 1)[1].split()
    except (FileNotFoundError, ProcessLookupError):
        return None
    return fields[0], int(fields[1])


def alive(pid):
    """True if pid exists and is not a zombie."""
    stat = proc_stat(pid)
    return stat is not None and stat[0] != 'Z'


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


def log(msg):
    print(msg, file=sys.stderr, flush=True)


class MachineProcessTest(unittest.TestCase):
    # pylint: disable=missing-function-docstring

    def setUp(self):
        reason = skip_reason()
        if reason:
            self.skipTest(reason)
        self.machines = []
        self.scratch = tempfile.mkdtemp(prefix='scratch-', dir=TMPDIR)

    def tearDown(self):
        for machine in self.machines:
            try:
                machine.stop()
            except MachineError:
                pass
        shutil.rmtree(self.scratch)
        self.assertEqual(children(), [], 'processes left behind')
        self.assertEqual(os.listdir(TMPDIR), [], 'temporary files left')
        self.assertEqual([m for m in sys.modules
                          if m.startswith('qemu._qemu_')], [])

    def machine(self, args, name, **kwargs):
        machine = MachineProcess(BINARY, args, name=name, **kwargs)
        self.machines.append(machine)
        return machine

    def stopped(self, pid):
        """Send SIGSTOP to pid; the machine is killed in tearDown."""
        os.kill(pid, signal.SIGSTOP)
        deadline = time.monotonic() + 5
        while proc_stat(pid)[0] != 'T' and time.monotonic() < deadline:
            time.sleep(0.01)

    def test_two_machines(self):
        a = self.machine(MACHINE + ['-name', 'u34-a'], 'u34-a')
        b = self.machine(MACHINE + ['-name', 'u34-b', '-S'], 'u34-b')
        with a, b:
            log(f'pids: parent={os.getpid()} a={a.pid} b={b.pid}')
            self.assertNotEqual(a.pid, b.pid)
            self.assertNotIn(os.getpid(), (a.pid, b.pid))
            self.assertEqual(proc_stat(a.pid)[1], os.getpid())
            self.assertEqual(proc_stat(b.pid)[1], os.getpid())

            self.assertEqual(a.command('query-name'), {'name': 'u34-a'})
            self.assertEqual(b.command('query-name'), {'name': 'u34-b'})

            sa, sb = a.command('query-status'), b.command('query-status')
            log(f'query-status: a={sa} b={sb}')
            self.assertEqual((sa['status'], sa['running']), ('running', True))
            self.assertEqual((sb['status'], sb['running']),
                             ('prelaunch', False))
            ha, hb = a.hmp('info status'), b.hmp('info status')
            log(f'info status: a={ha!r} b={hb!r}')
            self.assertEqual(ha, 'VM status: running\r\n')
            self.assertEqual(hb, 'VM status: paused (prelaunch)\r\n')

            # Change each runstate through its own link only.
            self.assertEqual(a.command('stop'), {})
            self.assertEqual(b.command('cont'), {})
            sa, sb = a.command('query-status'), b.command('query-status')
            log(f'after stop/cont: a={sa} b={sb}')
            self.assertEqual(sa['status'], 'paused')
            self.assertEqual(sb['status'], 'running')

            with self.assertRaises(CommandError) as cm:
                a.command('no-such-command')
            self.assertEqual(cm.exception.error_class, 'CommandNotFound')
            self.assertEqual(a.command('query-status')['status'], 'paused')

        log(f'exit: a={a.exitcode} b={b.exitcode}')
        self.assertEqual((a.exitcode, b.exitcode), (0, 0))
        self.assertFalse(alive(a.pid))
        self.assertFalse(alive(b.pid))

    def test_invalid_machine(self):
        m = self.machine(['-M', 'no-such-machine'], 'u34-bad')
        with self.assertRaises(LaunchError) as cm:
            m.start()
        log(f'invalid machine: exitcode={cm.exception.exitcode} '
            f'output={cm.exception.output!r}')
        self.assertEqual(cm.exception.exitcode, 1)
        self.assertIn('no-such-machine', cm.exception.output)
        self.assertFalse(m.running)
        self.assertEqual(m.stop(), 1)
        with self.assertRaises(MachineError):
            m.start()

    def test_missing_binary(self):
        for ewp in (True, False):
            m = MachineProcess('/nonexistent/qemu-system-arm', MACHINE,
                               name='u34-nobin', exit_with_parent=ewp)
            with self.assertRaises(LaunchError) as cm:
                m.start()
            self.assertIsNone(cm.exception.exitcode)
            self.assertIsNone(m.pid)

    @unittest.skipUnless(EXIT_WITH_PARENT, 'no exit-with-parent here')
    def test_no_exit_with_parent_support(self):
        fake = os.path.join(self.scratch, 'old-qemu')
        with open(fake, 'w', encoding='ascii') as f:
            f.write('#!/bin/sh\necho "usage: old-qemu [options]"\n')
        os.chmod(fake, 0o755)
        m = MachineProcess(fake, MACHINE, name='u34-old')
        with self.assertRaisesRegex(LaunchError, '10.2'):
            m.start()
        self.assertIsNone(m.pid)

    def test_launch_timeout(self):
        # A server=on,wait=on chardev blocks QEMU before its main loop,
        # so the QMP greeting never comes.
        sock = os.path.join(self.scratch, 'blk.sock')
        m = self.machine(MACHINE + ['-chardev',
                                    f'socket,id=blk,path={sock},'
                                    'server=on,wait=on'],
                         'u34-blocked', launch_timeout=2)
        start = time.monotonic()
        with self.assertRaises(LaunchError) as cm:
            m.start()
        elapsed = time.monotonic() - start
        log(f'launch timeout: {elapsed:.2f} s, {cm.exception}, '
            f'exitcode={cm.exception.exitcode}, '
            f'cause={type(cm.exception.__cause__).__name__}')
        self.assertIn('no QMP greeting within 2', str(cm.exception))
        self.assertEqual(cm.exception.exitcode, -signal.SIGKILL)
        self.assertLess(elapsed, 2 + 4)
        self.assertFalse(m.running)

    def test_launch_cleanup_kills(self):
        # The launch fails after QEMU is up; launch()'s own cleanup does
        # not send quit, so it has to kill the process and raises
        # AbnormalShutdown, which start() must turn into LaunchError.
        real = _QMPMachine._post_launch

        def failing_post_launch(vm):
            real(vm)
            raise OSError('injected post-launch failure')

        m = self.machine(MACHINE, 'u34-cleanup')
        with mock.patch.object(_QMPMachine, '_post_launch',
                               failing_post_launch):
            with self.assertRaises(LaunchError) as cm:
                m.start()
        log(f'launch cleanup: {cm.exception}, '
            f'exitcode={cm.exception.exitcode}, '
            f'cause={type(cm.exception.__cause__).__name__}')
        self.assertEqual(type(cm.exception.__cause__).__name__,
                         'AbnormalShutdown')
        self.assertEqual(cm.exception.exitcode, -signal.SIGKILL)
        with self.assertRaises(MachineError):
            m.start()

    def test_machine_killed(self):
        m = self.machine(MACHINE, 'u34-killed')
        m.start()
        pid = m.pid
        os.kill(pid, signal.SIGKILL)
        with self.assertRaises(MachineExited) as cm:
            m.command('query-status')
        log(f'killed: pid={pid} exitcode={cm.exception.exitcode}')
        self.assertEqual(cm.exception.exitcode, -signal.SIGKILL)
        self.assertFalse(m.running)
        self.assertFalse(alive(pid))
        self.assertEqual(m.stop(), -signal.SIGKILL)
        with self.assertRaises(MachineError):
            m.command('query-status')

    def test_command_timeout_and_kill(self):
        m = self.machine(MACHINE, 'u34-hung', command_timeout=1)
        m.start()
        self.stopped(m.pid)
        start = time.monotonic()
        with self.assertRaises(MachineError) as cm:
            m.command('query-status')
        elapsed = time.monotonic() - start
        log(f'command timeout: {elapsed:.2f} s, {cm.exception}')
        self.assertNotIsInstance(cm.exception, MachineExited)
        self.assertGreaterEqual(elapsed, 1)
        self.assertLess(elapsed, 1.5)  # no exit grace on a live machine
        self.assertTrue(m.running)
        self.assertEqual(m.kill(), -signal.SIGKILL)
        self.assertFalse(alive(m.pid))
        self.assertEqual(m.kill(), -signal.SIGKILL)

    def test_stop_falls_back_to_sigkill(self):
        m = self.machine(MACHINE, 'u34-sigkill', command_timeout=1,
                         shutdown_timeout=1)
        m.start()
        self.stopped(m.pid)
        start = time.monotonic()
        with self.assertRaisesRegex(MachineError, 'process killed'):
            m.stop()
        elapsed = time.monotonic() - start
        log(f'sigkill fallback: {elapsed:.2f} s, exitcode={m.exitcode}')
        self.assertEqual(m.exitcode, -signal.SIGKILL)
        self.assertFalse(alive(m.pid))
        self.assertLess(elapsed, 5)

    def test_stop_race_deterministic(self):
        # The process exits after stop() has seen it running and before
        # quit is answered: stop() must return the exit status.
        m = self.machine(MACHINE, 'u34-race')
        m.start()
        m.hmp('quit')  # QEMUMachine does not know about an HMP quit
        os.waitid(os.P_PID, m.pid, os.WEXITED | os.WNOWAIT)
        vm = m._vm  # pylint: disable=protected-access
        real = vm.exitcode
        calls = itertools.count()
        with mock.patch.object(vm, 'exitcode',
                               lambda: None if next(calls) == 0 else real()):
            self.assertEqual(m.stop(), 0)
        self.assertFalse(alive(m.pid))

    def test_stop_race_repeated(self):
        results = []
        for i in range(20):
            m = self.machine(MACHINE, f'u34-race{i}')
            m.start()
            try:
                m.hmp('quit')
            except MachineExited as exc:
                results.append(exc.exitcode)
                continue
            results.append(m.stop())
        log(f'stop race x20: {results}')
        self.assertEqual(results, [0] * 20)

    def test_guest_quit(self):
        m = self.machine(MACHINE, 'u34-quit')
        m.start()
        self.assertEqual(m.command('quit'), {})
        self.assertEqual(m.stop(), 0)
        self.assertFalse(alive(m.pid))

    @unittest.skipUnless(EXIT_WITH_PARENT, 'no exit-with-parent here')
    def test_worker_thread_start(self):
        outcome = {}

        def run(machine, key, full):
            try:
                machine.start()
                if full:
                    outcome[key + '-status'] = machine.command('query-status')
                    outcome[key + '-exit'] = machine.stop()
            except MachineError as exc:
                outcome[key] = exc

        refused = self.machine(MACHINE, 'u34-thread')
        allowed = self.machine(MACHINE, 'u34-thread-noewp',
                               exit_with_parent=False)
        for machine, key in ((refused, 'refused'), (allowed, 'allowed')):
            thread = threading.Thread(target=run,
                                      args=(machine, key, key == 'allowed'))
            thread.start()
            thread.join()
        log(f'worker thread: {outcome}')
        self.assertIsInstance(outcome.get('refused'), MachineError)
        self.assertIn('main thread', str(outcome['refused']))
        self.assertIsNone(refused.pid)
        self.assertNotIn('allowed', outcome)
        self.assertEqual(outcome['allowed-status']['status'], 'running')
        self.assertEqual(outcome['allowed-exit'], 0)

    @unittest.skipUnless(EXIT_WITH_PARENT, 'no exit-with-parent here')
    def test_coordinator_dies(self):
        # The killed coordinator cannot clean its temporary directory;
        # give it one under scratch, which tearDown removes.
        child = textwrap.dedent(f'''
            import sys, time
            sys.dont_write_bytecode = True
            sys.path[:0] = {SYS_PATH!r}
            from pyqemu import MachineProcess
            m = MachineProcess({BINARY!r}, {MACHINE!r}, name='u34-orphan')
            m.start()
            print(m.pid, flush=True)
            time.sleep(120)
            ''')
        env = dict(os.environ, TMPDIR=self.scratch)
        with subprocess.Popen([sys.executable, '-c', child], env=env,
                              stdout=subprocess.PIPE, text=True) as coord:
            try:
                qemu_pid = int(coord.stdout.readline())
            finally:
                coord.kill()
                coord.wait()
        log(f'coordinator {coord.pid} killed, machine pid {qemu_pid}')
        deadline = time.monotonic() + 10
        while alive(qemu_pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        if alive(qemu_pid):
            os.kill(qemu_pid, signal.SIGKILL)
            self.fail(f'machine {qemu_pid} outlived its coordinator')

    def test_extension_guard(self):
        name = 'qemu._qemu_u34test'
        sys.modules[name] = types.ModuleType(name)
        try:
            m = self.machine(MACHINE, 'u34-guard')
            with self.assertRaises(ExtensionLoadedError):
                m.start()
            self.assertIsNone(m.pid)
        finally:
            del sys.modules[name]

    def test_name_is_sanitized(self):
        m = self.machine(MACHINE, '../evil name/x')
        m.start()
        entries = [e for e in os.listdir(TMPDIR) if e.startswith('pyqemu-')]
        log(f'temporary directory for {m.name!r}: {entries}')
        self.assertEqual(len(entries), 1)
        self.assertTrue(entries[0].startswith('pyqemu-.._evil_name_x-'))
        self.assertEqual(m.stop(), 0)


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
