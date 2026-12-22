#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# Subprocess isolation and QMP control of two machines (pyqemu U34,
# async QMP client U101).
#
# Starts two stock qemu-system-arm machines through pyqemu.MachineProcess,
# each in its own process with its own QMP socket, exchanges commands
# with both, and stops them.  The failure cases cover an invalid launch,
# a launch that never greets, a machine that dies, hangs or exits while
# being stopped, a coordinator that dies without stopping its machine,
# a worker-thread start and a coordinator that has loaded the extension.
# The U101 cases cover QMP event delivery, use from inside a running
# asyncio loop and commands from several threads; the U317 cases the
# public event object (machine.events: listeners, async iteration,
# drops, the end of the waits at stop) of both machine kinds.  The U312
# cases drive pyqemu.board.SpawnedMachine's QMP side (the same async
# client) against a stock QEMU instead of a pyqemu child.  Every case
# checks that no process, no QMP loop thread and no temporary directory
# is left behind.
#
# The coordinator is pure Python: it imports pyqemu from the source tree
# and the async qemu.qmp client, never the qemu._qemu_<target> extension.
#
# Usage: test_subprocess.py --binary <qemu-system-arm> [unittest args]
#    or: PYQEMU_TEST_BINARY=<qemu-system-arm> python3 -m pytest <this file>
# Needs qemu.qmp (installed in the build's pyvenv) and a POSIX host with
# /proc for the orphan checks.  Exits 77 (skip) when no binary is given,
# qemu.qmp is missing or the host is not POSIX.

import argparse
import asyncio
import itertools
import os
import shutil
import signal
import socket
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
# Only the qemu.qmp prerequisite is a reason to skip; a pyqemu name that
# is missing (an API regression) fails the import below.
try:
    import qemu.qmp  # noqa: F401  pylint: disable=unused-import
    IMPORT_ERROR = None
except ImportError as exc:  # qemu.qmp is not installed
    IMPORT_ERROR = exc
    EXIT_WITH_PARENT = False
if IMPORT_ERROR is None:
    from pyqemu import (CommandError, ExtensionLoadedError, LaunchError,
                        MachineError, MachineExited, MachineProcess,
                        QMPEvents)
    from pyqemu import process
    from pyqemu.process import (EXIT_WITH_PARENT, _LoopClosed, _LoopThread,
                                _QMPClient)
    from pyqemu import board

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


def poll(predicate, timeout=10.0):
    """Wait until predicate() is true; False if it never became so."""
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.01)
    return True


def sync_waiters(events):
    """Threads blocked in events.wait(): the waiters of its Condition
    (a CPython detail of threading.Condition, used to sequence tests)."""
    return len(events._cond._waiters)  # pylint: disable=protected-access


def async_waiters(events):
    """Pending asyncio waits (get, async iteration) of events."""
    return len(events._waiters)  # pylint: disable=protected-access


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
        self.assertEqual([t.name for t in threading.enumerate()
                          if t.name.startswith('pyqemu-qmp-')], [],
                         'QMP loop threads left behind')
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
        self.assertIsNone(m.pid)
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
        self.assertIsNone(m.pid)

    def test_launch_cleanup_kills(self):
        # The launch fails after QEMU is up and has greeted; the launch
        # cleanup does not send quit, so it has to kill the live process
        # after the exit grace, and start() raises LaunchError.
        real = _QMPClient.connect

        async def failing_connect(client, *args, **kwargs):
            await real(client, *args, **kwargs)
            raise OSError('injected post-launch failure')

        m = self.machine(MACHINE, 'u34-cleanup')
        with mock.patch.object(_QMPClient, 'connect', failing_connect):
            with self.assertRaises(LaunchError) as cm:
                m.start()
        log(f'launch cleanup: {cm.exception}, '
            f'exitcode={cm.exception.exitcode}, '
            f'cause={type(cm.exception.__cause__).__name__}')
        self.assertIsInstance(cm.exception.__cause__, OSError)
        self.assertIn('injected post-launch failure',
                      str(cm.exception.__cause__))
        self.assertIn('cleanup had to kill the process', str(cm.exception))
        self.assertEqual(cm.exception.exitcode, -signal.SIGKILL)
        self.assertFalse(m.running)
        self.assertIsNone(m.pid)
        with self.assertRaises(MachineError):
            m.start()

    def test_launch_loop_failure(self):
        # A failure between the fork and the QMP connect (here: the QMP
        # loop thread cannot be created) still reaps the child, closes
        # the socket and removes the temporary directory.
        def broken_loop(*_args, **_kwargs):
            raise RuntimeError('injected loop failure')

        m = self.machine(MACHINE, 'u101-noloop')
        with mock.patch.object(process, '_LoopThread', broken_loop):
            with self.assertRaises(LaunchError) as cm:
                m.start()
        log(f'loop failure: {cm.exception}, '
            f'exitcode={cm.exception.exitcode}')
        self.assertIsInstance(cm.exception.__cause__, RuntimeError)
        self.assertEqual(cm.exception.exitcode, -signal.SIGKILL)
        self.assertIsNone(m.pid)
        self.assertFalse(m.running)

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
        m.hmp('quit')  # the coordinator does not know about an HMP quit
        os.waitid(os.P_PID, m.pid, os.WEXITED | os.WNOWAIT)
        proc = m._proc  # pylint: disable=protected-access
        real = proc.poll
        calls = itertools.count()
        with mock.patch.object(proc, 'poll',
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

    def test_qmp_events(self):
        # U101: events are taken off the QMP stream as they arrive, kept
        # in a bounded buffer, and handed out by wait_event/drain_events.
        m = self.machine(MACHINE, 'u101-events', max_events=4)
        m.start()
        self.assertEqual(m.command('stop'), {})
        event = m.wait_event('STOP', timeout=5)
        log(f'event: {event}')
        self.assertEqual(event['event'], 'STOP')
        self.assertIn('timestamp', event)
        self.assertEqual(m.command('cont'), {})
        self.assertEqual(m.wait_event('RESUME', timeout=5)['event'], 'RESUME')
        self.assertEqual(m.drain_events(), [])
        self.assertIsNone(m.wait_event('STOP', timeout=0))

        # An event precedes the reply of the command that caused it on
        # the stream, so it is buffered once the command returns.
        for _ in range(3):
            m.command('stop')
            m.command('cont')
        names = [e['event'] for e in m.drain_events()]
        log(f'bounded buffer: {names}, dropped={m.events_dropped}')
        self.assertEqual(names, ['STOP', 'RESUME', 'STOP', 'RESUME'])
        self.assertEqual(m.events_dropped, 2)
        # Nothing piles up in the library's default listener: the
        # override of the private _event_dispatch hook bypasses it.
        listener = m._client.events  # pylint: disable=protected-access
        self.assertEqual(listener.history, ())
        self.assertTrue(listener.empty())

        # wait_event takes the named event and leaves the others.
        m.command('stop')
        m.command('system_reset')
        reset = m.wait_event('RESET', timeout=5)
        self.assertEqual(reset['data']['guest'], False)
        self.assertEqual([e['event'] for e in m.drain_events()], ['STOP'])

        self.assertEqual(m.stop(), 0)
        # Events stay readable after the process is reaped; a stopped
        # machine does not block a waiter.
        shutdown = m.wait_event('SHUTDOWN', timeout=5)
        log(f'after stop: {shutdown}')
        self.assertEqual(shutdown['data']['reason'], 'host-qmp-quit')
        self.assertIsNone(m.wait_event('NO_SUCH_EVENT'))
        never = self.machine(MACHINE, 'u101-never')
        self.assertIsNone(never.wait_event('STOP'))  # does not block

    def test_inside_asyncio_loop(self):
        # U101: the coordinator's own event loop is running; the machine
        # uses its private one, so neither the sync calls nor the calls
        # moved off the loop with to_thread collide with it.
        async def main():
            m = self.machine(MACHINE + ['-name', 'u101-asyncio'],
                             'u101-asyncio')
            m.start()
            self.assertEqual(m.command('query-name'),
                             {'name': 'u101-asyncio'})
            status, hmp = await asyncio.gather(
                asyncio.to_thread(m.command, 'query-status'),
                asyncio.to_thread(m.hmp, 'info status'))
            self.assertEqual(status['status'], 'running')
            self.assertEqual(hmp, 'VM status: running\r\n')
            m.command('stop')
            event = await asyncio.to_thread(m.wait_event, 'STOP', 5)
            self.assertEqual(event['event'], 'STOP')
            return await asyncio.to_thread(m.stop)

        self.assertEqual(asyncio.run(main()), 0)

    def test_loop_close_releases_callers(self):
        # U101: closing a machine's QMP loop is bounded and releases a
        # caller even when its task ignores cancellation.  close() gives
        # up on the deliberately stubborn task by design, so under -X dev
        # asyncio logs "Task was destroyed but it is pending!" for it
        # (and for close()'s own cancel task) when it is collected: an
        # expected message, not a leak.
        async def stubborn():
            while True:
                try:
                    await asyncio.sleep(10)
                except asyncio.CancelledError:
                    continue

        loop = _LoopThread('u101-close')
        outcome = {}

        def caller():
            try:
                loop.call(stubborn())
            except Exception as exc:  # pylint: disable=broad-except
                outcome['exc'] = exc

        thread = threading.Thread(target=caller)
        thread.start()
        time.sleep(0.1)
        start = time.monotonic()
        with mock.patch.object(process, '_TEARDOWN_TIMEOUT', 0.2):
            loop.close()
            loop.close()  # idempotent
        elapsed = time.monotonic() - start
        thread.join(5)
        log(f'loop close: {elapsed:.2f} s, {outcome!r}')
        self.assertFalse(thread.is_alive())
        self.assertIsInstance(outcome.get('exc'), _LoopClosed)
        self.assertLess(elapsed, 3)
        with self.assertRaises(_LoopClosed):
            loop.call(asyncio.sleep(0))

    def test_commands_from_threads(self):
        # U101: a machine started on the main thread (exit_with_parent
        # on) is driven concurrently from worker threads and stopped
        # from one of them.
        m = self.machine(MACHINE + ['-name', 'u101-threads'], 'u101-threads')
        m.start()
        results, errors, outcome = [], [], {}

        def worker():
            try:
                for _ in range(25):
                    results.append(m.command('query-name'))
            except Exception as exc:  # pylint: disable=broad-except
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        log(f'threads: {len(results)} answers, errors={errors!r}')
        self.assertEqual(errors, [])
        self.assertEqual(results, [{'name': 'u101-threads'}] * 100)

        def stopper():
            outcome['exit'] = m.stop()

        thread = threading.Thread(target=stopper)
        thread.start()
        thread.join()
        self.assertEqual(outcome, {'exit': 0})
        self.assertFalse(alive(m.pid))

    def test_event_listeners(self):
        # U317: machine.events delivers every event to its listeners on
        # the machine's QMP thread, named ones only to a filtered
        # listener, and keeps the bounded buffer apart (max_events=0:
        # buffer nothing, count every drop).  Each machine has its own
        # object.
        a = self.machine(MACHINE, 'u317-a', max_events=0)
        b = self.machine(MACHINE, 'u317-b')
        self.assertIsInstance(a.events, QMPEvents)
        self.assertIs(a.events, a.events)
        self.assertIsNot(a.events, b.events)
        everything, stops, threads, reentrant = [], [], set(), []

        def on_any(event):
            everything.append(event['event'])
            threads.add(threading.current_thread().name)

        def on_reentrant(event):
            # drain and a non-blocking wait are fine; a blocking wait
            # from the QMP thread would hang it, so it is refused
            reentrant.append(a.events.wait('X', timeout=0))
            reentrant.append(a.events.drain())
            try:
                a.events.wait('X', timeout=1)
            except MachineError as exc:
                reentrant.append(type(exc).__name__)

        def broken(event):
            raise RuntimeError(f'listener fault on {event["event"]}')

        a.events.add_listener(broken)
        a.events.add_listener(on_any)
        a.events.add_listener(stops.append, 'STOP')
        a.events.add_listener(on_reentrant, 'RESUME')
        with a, b:
            with self.assertLogs('pyqemu.process', 'ERROR') as logs:
                a.command('stop')
                a.command('cont')
            self.assertEqual(len(logs.records), 2)
            self.assertIn('listener fault on RESUME',
                          str(logs.records[1].exc_info[1]))
            a.events.remove_listener(broken)
            b.command('stop')
            log(f'listeners: {everything} {threads} {reentrant}')
            self.assertEqual(everything, ['STOP', 'RESUME'])
            self.assertEqual([e['event'] for e in stops], ['STOP'])
            self.assertEqual(threads, {'pyqemu-qmp-u317-a'})
            self.assertEqual(reentrant, [None, [], 'MachineError'])
            self.assertEqual(a.events.drain(), [])
            self.assertEqual((a.events.dropped, a.events_dropped), (2, 2))
            self.assertEqual(a.events.max_events, 0)
            self.assertEqual([e['event'] for e in b.events.drain()], ['STOP'])
            self.assertEqual(b.events.dropped, 0)
            # Removed listeners hear nothing more; the wheel's default
            # listener stays empty.
            a.events.remove_listener(on_any)
            a.events.remove_listener(on_any)  # not an error
            a.events.remove_listener(on_reentrant)
            a.command('stop')
            self.assertEqual(everything, ['STOP', 'RESUME'])
            self.assertEqual(len(stops), 2)
            # pylint: disable-next=protected-access
            listener = a._client.events
            self.assertEqual(listener.history, ())
            self.assertTrue(listener.empty())

    def test_event_async_iteration(self):
        # U317: async iteration and get() from a running asyncio loop:
        # buffered events first, then events that arrive while awaiting;
        # a timed-out or cancelled wait loses nothing and leaves no
        # waiter; stop() ends the iteration instead of hanging it.
        m = self.machine(MACHINE, 'u317-async', max_events=3)

        async def main():
            self.assertEqual([e async for e in m.events], [])  # not started
            m.start()
            m.command('stop')  # buffered before anyone iterates
            stream = m.events.watch('STOP', 'RESUME')
            self.assertIs(stream.__aiter__(), stream)
            self.assertEqual((await anext(stream))['event'], 'STOP')

            # arrives while a task awaits it
            pending = asyncio.ensure_future(m.events.get('RESUME'))
            await asyncio.sleep(0.1)
            self.assertFalse(pending.done())
            await asyncio.to_thread(m.command, 'cont')
            self.assertEqual((await pending)['event'], 'RESUME')

            self.assertIsNone(await m.events.get('RESET', timeout=0.1))
            with self.assertRaises(asyncio.TimeoutError):
                await asyncio.wait_for(anext(stream), 0.1)
            self.assertEqual(m.events._waiters, {})  # pylint: disable=W0212
            m.command('system_reset')  # nobody waits: buffered
            self.assertEqual((await m.events.get('RESET'))['event'], 'RESET')

            # Overflow while nobody reads: the oldest go, counted.
            for _ in range(3):
                m.command('stop')
                m.command('cont')
            self.assertEqual(m.events.dropped, 3)
            names = [(await anext(stream))['event'] for _ in range(3)]
            self.assertEqual(names, ['RESUME', 'STOP', 'RESUME'])

            # stop() from another thread ends a pending iteration after
            # the last events (SHUTDOWN) are taken.
            async def collect():
                return [e['event'] async for e in m.events]

            task = asyncio.ensure_future(collect())
            await asyncio.sleep(0.1)
            self.assertFalse(task.done())
            self.assertEqual(await asyncio.to_thread(m.stop), 0)
            seen = await asyncio.wait_for(task, 10)
            log(f'async iteration after stop: {seen}')
            self.assertIn('SHUTDOWN', seen)
            self.assertEqual([e async for e in m.events], [])
            self.assertIsNone(await m.events.get())
            self.assertEqual(m.events._waiters, {})  # pylint: disable=W0212
            this = asyncio.current_task()
            return [t for t in asyncio.all_tasks() if t is not this]

        self.assertEqual(asyncio.run(main()), [])

    def test_event_waits_end_at_stop(self):
        # U317: waits blocked in worker threads and in another thread's
        # asyncio loop are released by stop() (from yet another thread)
        # with None; an event goes to exactly one waiter.
        m = self.machine(MACHINE, 'u317-wait')
        m.start()
        results = []
        lock = threading.Lock()

        def blocked(how):
            if how == 'wait':
                event = m.events.wait('NEVER')
            elif how == 'wait_event':
                event = m.wait_event('NEVER')
            elif how == 'get':
                event = asyncio.run(m.events.get('NEVER'))
            else:
                event = asyncio.run(anext(m.events.watch('NEVER'), 'end'))
            with lock:
                results.append((how, event))

        def stop_waiter():
            event = m.events.wait('STOP', 10)
            with lock:
                results.append(('stop', event and event['event']))

        hows = ('wait', 'wait_event', 'get', 'iterate')
        threads = [threading.Thread(target=blocked, args=(how,))
                   for how in hows]
        threads += [threading.Thread(target=stop_waiter) for _ in range(2)]
        for thread in threads:
            thread.start()
        # every waiter is blocked before the event: 4 threads in wait(),
        # 2 futures of the asyncio loops
        self.assertTrue(poll(lambda: sync_waiters(m.events) == 4 and
                             async_waiters(m.events) == 2))
        m.command('stop')
        self.assertTrue(poll(lambda: len(results) == 1))
        self.assertTrue(poll(lambda: sync_waiters(m.events) == 3))
        with lock:
            self.assertEqual(results, [('stop', 'STOP')])
        stopper = threading.Thread(target=m.stop)
        stopper.start()
        stopper.join(30)
        for thread in threads:
            thread.join(10)
            self.assertFalse(thread.is_alive())
        log(f'released waits: {results}')
        self.assertEqual(sorted(results, key=repr), sorted(
            [('stop', 'STOP'), ('stop', None), ('wait', None),
             ('wait_event', None), ('get', None), ('iterate', 'end')],
            key=repr))
        self.assertEqual(m.events._waiters, {})  # pylint: disable=W0212

    def test_listener_cannot_stop(self):
        # U317: a listener runs on the machine's QMP loop thread, which
        # stop/kill/start/command would wait for (or wait for _lock held
        # by a stop() that waits for it): they raise MachineError at
        # once.  The machine is stopped from another thread, woken by
        # the listener; a waiter is released and nothing is left.
        m = self.machine(MACHINE, 'u317-hazard')
        m.start()
        refused, wake = [], threading.Event()
        calls = {'stop': m.stop, 'kill': m.kill, 'start': m.start,
                 'command': lambda: m.command('query-status')}

        def listener(event):
            for what, call in calls.items():
                start = time.monotonic()
                try:
                    call()
                    refused.append((event['event'], what, 'returned'))
                except MachineError as exc:
                    refused.append((event['event'], what,
                                    type(exc).__name__,
                                    time.monotonic() - start < 1))
            wake.set()

        m.events.add_listener(listener, 'STOP', 'SHUTDOWN')
        released = {}

        def waiter():
            released['event'] = m.events.wait('NEVER')

        def stopper():
            wake.wait(10)
            released['exit'] = m.stop()

        threads = [threading.Thread(target=waiter),
                   threading.Thread(target=stopper)]
        for thread in threads:
            thread.start()
        self.assertTrue(poll(lambda: sync_waiters(m.events) == 1))
        start = time.monotonic()
        self.assertEqual(m.command('stop'), {})
        self.assertLess(time.monotonic() - start, 3)
        for thread in threads:
            thread.join(30)
            self.assertFalse(thread.is_alive())
        log(f'listener hazard: {refused} {released}')
        self.assertEqual(released, {'event': None, 'exit': 0})
        # STOP's listener, then SHUTDOWN's while stopper's stop() holds
        # _lock: all refused promptly, none deadlocked
        expected = [(name, what, 'MachineError', True)
                    for name in ('STOP', 'SHUTDOWN') for what in calls]
        self.assertEqual(refused, expected)
        self.assertFalse(alive(m.pid))
        # tearDown checks: no process, loop thread or tmpdir left

    def test_waiters_released_on_failed_teardown(self):
        # U317: even if closing the QMP link fails, the reaped machine
        # releases its event waiters and removes its tmpdir.
        m = self.machine(MACHINE, 'u317-teardown')
        m.start()
        real = m._teardown_link  # pylint: disable=protected-access
        released = {}

        def broken(client, loop):
            real(client, loop)
            raise RuntimeError('teardown fault')

        def waiter():
            released['event'] = m.events.wait('NEVER')

        thread = threading.Thread(target=waiter)
        thread.start()
        self.assertTrue(poll(lambda: sync_waiters(m.events) == 1))
        with mock.patch.object(m, '_teardown_link', broken):
            with self.assertRaisesRegex(RuntimeError, 'teardown fault'):
                m.kill()
        thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(released, {'event': None})
        self.assertIsNone(m.events.wait())


class SpawnedQMPTest(unittest.TestCase):
    """
    U312: SpawnedMachine's QMP side (connect, qmp, close, kill and the
    exit races) on the async client, against a stock QEMU child that a
    SpawnedMachine adopts after its launch, so no extension is needed.
    """
    # pylint: disable=missing-function-docstring,protected-access

    def setUp(self):
        reason = skip_reason()
        if reason:
            self.skipTest(reason)
        self.machines = []

    def tearDown(self):
        for sm in self.machines:
            sm.kill()
        self.assertEqual(children(), [], 'processes left behind')
        self.assertEqual([t.name for t in threading.enumerate()
                          if t.name.startswith('pyqemu-qmp-')], [],
                         'QMP loop threads left behind')
        self.assertNotIn('qemu.qmp.legacy', sys.modules)
        self.assertEqual([m for m in sys.modules
                          if m.startswith('qemu._qemu_')], [])

    def launch(self, args=(), max_events=None, launch_timeout=10.0):
        """QEMU on a QMP socketpair and an unconnected SpawnedMachine."""
        if max_events is None:
            max_events = board._SPAWN_MAX_EVENTS
        sock, child = socket.socketpair()
        # pylint: disable-next=consider-using-with
        output = tempfile.TemporaryFile(mode='w+b')
        command = [BINARY, '-display', 'none', '-chardev',
                   f'socket,id=mon,fd={child.fileno()}',
                   '-mon', 'chardev=mon,mode=control'] + MACHINE + list(args)
        try:
            # pylint: disable-next=consider-using-with
            proc = subprocess.Popen(command, stdin=subprocess.DEVNULL,
                                    stdout=output, stderr=output,
                                    pass_fds=(child.fileno(),))
        finally:
            child.close()
        sm = object.__new__(board.SpawnedMachine)
        sm._proc = proc
        sm._qmp = sm._qmp_loop = None
        sm._events = QMPEvents(max_events)
        sm._stderr = output
        sm._output = sm._exitcode = sm._session = None
        sm._launch_timeout = launch_timeout
        sm._shutdown_timeout = 10.0
        self.machines.append(sm)
        return sm, sock

    def spawned(self, args=(), **kwargs):
        sm, sock = self.launch(args, **kwargs)
        sm._connect(sock)
        return sm

    def test_commands_events_close(self):
        sm = self.spawned(['-name', 'u312-spawn'], max_events=4)
        self.assertIsInstance(sm._qmp, _QMPClient)
        self.assertEqual(sm.qmp('query-name'), {'name': 'u312-spawn'})
        self.assertEqual(sm.qmp('query-status')['status'], 'running')
        with self.assertRaises(CommandError) as cm:
            sm.qmp('no-such-command')
        self.assertEqual(cm.exception.error_class, 'CommandNotFound')
        with self.assertRaises(CommandError):
            sm.rtc_time(prop='no-such-property')
        # An event precedes the reply of the command that caused it, so
        # it is drained into the bounded backlog by the time qmp()
        # returns; nothing piles up in the library's default listener.
        for _ in range(3):
            sm.qmp('stop')
            sm.qmp('cont')
        names = [e['event'] for e in sm.events.drain()]
        log(f'spawned events: {names}, dropped={sm.events.dropped}')
        self.assertEqual(names, ['STOP', 'RESUME', 'STOP', 'RESUME'])
        self.assertEqual(sm.events.dropped, 2)
        self.assertEqual(sm._qmp.events.history, ())
        self.assertTrue(sm._qmp.events.empty())
        pid = sm.pid
        self.assertEqual(sm.close(), 0)
        self.assertFalse(alive(pid))
        self.assertIsNone(sm._qmp)
        self.assertIsNone(sm._qmp_loop)
        with self.assertRaises(MachineError):
            sm.qmp('query-status')
        self.assertEqual(sm.close(), 0)

    def test_events_object(self):
        # U317: SpawnedMachine.events is the same QMPEvents API as
        # MachineProcess.events: listener, async iteration from a
        # running loop, drop counting, and the end of the waits once
        # the child is reaped (here by kill, not quit).
        sm = self.spawned(max_events=2)
        self.assertIsInstance(sm.events, QMPEvents)
        heard = []
        sm.events.add_listener(lambda e: heard.append(e['event']), 'STOP')

        async def main():
            sm.qmp('stop')
            first = await anext(sm.events.watch('STOP'))
            pending = asyncio.ensure_future(sm.events.get('RESUME'))
            await asyncio.sleep(0.1)
            await asyncio.to_thread(sm.qmp, 'cont')
            resumed = await pending
            for _ in range(2):
                sm.qmp('stop')
                sm.qmp('cont')
            names = [e['event'] for e in sm.events.drain()]
            task = asyncio.ensure_future(
                anext(sm.events.watch('NEVER'), 'end'))
            await asyncio.sleep(0.1)
            await asyncio.to_thread(sm.kill)
            return first['event'], resumed['event'], names, await task

        result = asyncio.run(main())
        log(f'spawned events object: {result} heard={heard}')
        self.assertEqual(result, ('STOP', 'RESUME', ['STOP', 'RESUME'],
                                  'end'))
        self.assertEqual(heard, ['STOP'] * 3)
        self.assertEqual(sm.events.dropped, 2)
        self.assertIsNone(sm.events.wait())
        self.assertEqual(sm.events._waiters, {})
        self.assertEqual(sm._qmp, None)

    def test_listener_cannot_close(self):
        # U317: qmp/close/kill (and _reap) from a listener, on the QMP
        # loop thread, raise MachineError at once instead of closing
        # that loop from itself; close() from the main thread then
        # releases a waiter.
        sm = self.spawned()
        refused = []
        calls = {'qmp': lambda: sm.qmp('query-status'), 'close': sm.close,
                 'kill': sm.kill, 'reap': lambda: sm._reap(None)}

        def listener(event):
            for what, call in calls.items():
                start = time.monotonic()
                try:
                    call()
                    refused.append((what, 'returned'))
                except MachineError as exc:
                    refused.append((what, type(exc).__name__,
                                    time.monotonic() - start < 1))

        sm.events.add_listener(listener, 'STOP')
        released = {}

        def waiter():
            released['event'] = sm.events.wait('NEVER')

        thread = threading.Thread(target=waiter)
        thread.start()
        self.assertTrue(poll(lambda: sync_waiters(sm.events) == 1))
        start = time.monotonic()
        self.assertEqual(sm.qmp('stop'), {})
        self.assertLess(time.monotonic() - start, 3)
        log(f'spawned listener hazard: {refused}')
        self.assertEqual(refused, [(what, 'MachineError', True)
                                   for what in calls])
        pid = sm.pid
        self.assertEqual(sm.close(), 0)
        thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(released, {'event': None})
        self.assertFalse(alive(pid))

    def test_waiters_released_on_failed_close(self):
        # U317: _close_qmp releases the event waiters even if closing
        # the QMP link fails.
        sm = self.spawned()
        real = board._close_qmp_link
        released = {}

        def broken(client, loop):
            real(client, loop)
            raise RuntimeError('teardown fault')

        def waiter():
            released['event'] = sm.events.wait('NEVER')

        thread = threading.Thread(target=waiter)
        thread.start()
        self.assertTrue(poll(lambda: sync_waiters(sm.events) == 1))
        with mock.patch.object(board, '_close_qmp_link', broken):
            with self.assertRaisesRegex(RuntimeError, 'teardown fault'):
                sm.kill()
        sm._stderr.close()  # _reap stopped before its output step
        thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(released, {'event': None})

    def test_exited_before_connect(self):
        # The child dies between its launch and the QMP connect: a typed
        # exit, reaped, not a LaunchError.
        sm, sock = self.launch()
        os.kill(sm.pid, signal.SIGKILL)
        os.waitid(os.P_PID, sm.pid, os.WEXITED | os.WNOWAIT)
        with self.assertRaises(MachineExited) as cm:
            sm._connect(sock)
        self.assertNotIsInstance(cm.exception, LaunchError)
        self.assertEqual(cm.exception.exitcode, -signal.SIGKILL)
        self.assertIsNone(sm.pid)

    def test_connect_timeout(self):
        # A server=on,wait=on chardev blocks QEMU before its greeting.
        path = os.path.join(TMPDIR, 'u312-blk.sock')
        sm, sock = self.launch(['-chardev', f'socket,id=blk,path={path},'
                                'server=on,wait=on'], launch_timeout=1)
        try:
            with self.assertRaises(LaunchError) as cm:
                sm._connect(sock)
        finally:
            if os.path.exists(path):  # the killed QEMU leaves it
                os.unlink(path)
        log(f'spawned connect timeout: {cm.exception}')
        self.assertIn('no QMP greeting within 1', str(cm.exception))
        self.assertEqual(cm.exception.exitcode, -signal.SIGKILL)
        self.assertIsNone(sm.pid)

    def test_killed_while_running(self):
        sm = self.spawned()
        pid = sm.pid
        os.kill(pid, signal.SIGKILL)
        with self.assertRaises(MachineExited) as cm:
            sm.qmp('query-status')
        self.assertEqual(cm.exception.exitcode, -signal.SIGKILL)
        self.assertFalse(alive(pid))
        self.assertEqual(sm.exitcode, -signal.SIGKILL)
        with self.assertRaises(MachineError):
            sm.qmp('query-status')

    def test_guest_quit_race(self):
        # The child quits on its own (HMP quit): the next command or
        # close() sees an exit, not a failure.
        sm = self.spawned()
        try:
            sm.qmp('human-monitor-command', **{'command-line': 'quit'})
        except MachineExited as exc:
            self.assertEqual(exc.exitcode, 0)
            return
        self.assertEqual(sm.close(), 0)

    def test_alive_failure(self):
        # No answer while the child stays alive: MachineError, the child
        # is left running for the caller; kill() reaps it.
        sm = self.spawned(launch_timeout=1)
        pid = sm.pid
        os.kill(pid, signal.SIGSTOP)
        deadline = time.monotonic() + 5
        while proc_stat(pid)[0] != 'T' and time.monotonic() < deadline:
            time.sleep(0.01)
        with self.assertRaises(MachineError) as cm:
            sm.qmp('query-status')
        log(f'spawned alive failure: {cm.exception}')
        self.assertNotIsInstance(cm.exception, MachineExited)
        self.assertIn('no QMP response to query-status within 1',
                      str(cm.exception))
        self.assertTrue(alive(pid))
        self.assertEqual(sm.kill(), -signal.SIGKILL)
        self.assertFalse(alive(pid))
        self.assertIsNone(sm._qmp_loop)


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
