# SPDX-License-Identifier: GPL-2.0-or-later
"""
One machine per subprocess, controlled over QMP.

A `MachineProcess` is one machine component: one QEMU process with its
own QMP connection.  QMP is the first control link between the
coordinator and a machine; the link protocol for machine-to-machine
traffic is D6/U36 and is not here.

Invariants:

- Machine lifetime is process lifetime.  Nothing in the coordinator
  refers to memory inside a machine; all interaction is QMP messages.
- The child is started with fork+exec (`subprocess.Popen`).  The
  coordinator must not have loaded ``qemu._qemu_<target>``, because
  that module installs atfork handlers and threads; `start` refuses to
  launch if it has.
- Each machine has a private QMP socket: a socketpair whose child end
  is passed to QEMU and closed in the parent after launch.
- Each machine has a private temporary directory for its log; it is
  removed when the process is reaped.
- `start` is bounded: if QEMU does not complete the QMP greeting within
  ``launch_timeout`` seconds (e.g. a ``server=on,wait=on`` chardev
  blocks it), the process is killed and `LaunchError` is raised.
- `stop` always reaps the process.  A failed graceful shutdown falls
  back to SIGKILL and is reported as `MachineError` after the kill; a
  process that exits on its own while being stopped is not a failure.

Exit with the coordinator (``exit_with_parent``, the default):

- The child is started with ``-run-with exit-with-parent=on`` (QEMU
  10.2 and later; `start` checks the binary's ``-help`` and raises
  `LaunchError` if it is missing).  QEMU then exits if the coordinator
  dies without stopping it.
- Linux implements it with ``PR_SET_PDEATHSIG`` (SIGTERM), which fires
  when the *thread* that forked the child exits, not the process.  So
  `start` must run on the main thread; it raises `MachineError` on any
  other thread.  FreeBSD (``PROC_PDEATHSIG_CTL``) and macOS (a kqueue
  thread watching the parent PID) track the process, but the same rule
  is applied on every platform.
- QEMU sets this up while parsing its options and does not re-check its
  parent afterwards, so a coordinator that dies between the exec and
  that point still leaves an orphan.
- On other platforms the option is not passed, and only `stop`, `kill`
  and the context manager clean up.

Control-link debt (to be replaced under D6/U36): the QMP client is the
synchronous ``qemu.qmp.legacy`` shim driven through ``qemu.machine``'s
``QEMUMachine`` (which documents itself as a test library, not for
production).  It runs its own event loop with ``run_until_complete``,
so a `MachineProcess` cannot be used from inside a running asyncio loop
and must be used from the thread that started it; QMP events are queued
and never drained.  The QMP client and process handling come from the
in-tree ``qemu.machine`` package and ``qemu.qmp``, both installed in
QEMU's build venv by configure.
"""

import asyncio
import logging
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from types import TracebackType
from typing import Any, Dict, List, Optional, Sequence, Type

from qemu.machine import QEMUMachine
from qemu.machine.machine import (
    AbnormalShutdown,
    QEMUMachineError,
    VMLaunchFailure,
)
from qemu.qmp import QMPError


LOG = logging.getLogger(__name__)

# Platforms where QEMU implements -run-with exit-with-parent=on
# (include/qemu/exit-with-parent.h).
EXIT_WITH_PARENT = sys.platform.startswith(('linux', 'freebsd', 'darwin'))


class MachineError(Exception):
    """A machine process could not be started, controlled or stopped."""


class ExtensionLoadedError(MachineError):
    """The coordinator has loaded a ``qemu._qemu_<target>`` extension."""


class LaunchError(MachineError):
    """The machine process failed to start or to answer on QMP."""

    def __init__(self, message: str, exitcode: Optional[int],
                 command: str, output: Optional[str]):
        super().__init__(message)
        self.exitcode = exitcode
        self.command = command
        self.output = output


class MachineExited(MachineError):
    """The machine process exited while the coordinator still used it."""

    def __init__(self, message: str, exitcode: Optional[int],
                 output: Optional[str]):
        super().__init__(message)
        self.exitcode = exitcode
        self.output = output


class CommandError(MachineError):
    """The machine answered a QMP command with an error response."""

    def __init__(self, command: str, error: Dict[str, Any]):
        self.command = command
        self.error_class = str(error.get('class', ''))
        self.desc = str(error.get('desc', ''))
        super().__init__(f'{command}: {self.error_class}: {self.desc}')


def loaded_extensions() -> List[str]:
    """Return the ``qemu._qemu_<target>`` modules loaded in this process."""
    return sorted(name for name in sys.modules
                  if name.startswith('qemu._qemu_'))


def supports_exit_with_parent(binary: str, timeout: float) -> bool:
    """True if ``binary -help`` lists ``-run-with exit-with-parent``."""
    proc = subprocess.run([binary, '-help'], stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          timeout=timeout, check=False, text=True,
                          errors='replace')
    return 'exit-with-parent' in proc.stdout


class _QMPMachine(QEMUMachine):
    """
    QEMUMachine with bounded launch and per-command QMP timeouts.

    - The QMP greeting must arrive within ``launch_timeout``; a watchdog
      kills the process otherwise, which fails the launch.
    - Cleanup after a failed launch waits ``exit_grace``, not 30 s.
    - Before the SIGKILL fallback of a failed graceful shutdown, give a
      process that is already exiting ``exit_grace`` to finish.
    """

    def __init__(self, *args: Any, command_timeout: Optional[float],
                 launch_timeout: float, exit_grace: float, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self._command_timeout = command_timeout
        self._launch_timeout = launch_timeout
        self._exit_grace = exit_grace
        self._launching = False
        self.launch_timed_out = False

    @property
    def command_line(self) -> str:
        """The full QEMU command line of the last launch."""
        return ' '.join(self._qemu_full_args)

    def launch(self) -> None:
        self._launching = True
        try:
            super().launch()
        finally:
            self._launching = False

    def wait(self, timeout: Optional[int] = 30) -> None:
        if self._launching:
            timeout = max(1, int(self._exit_grace))
        super().wait(timeout)

    def _launch_expired(self) -> None:
        self.launch_timed_out = True
        popen = self._popen
        if popen is not None and popen.poll() is None:
            popen.kill()

    def _post_launch(self) -> None:
        watchdog = threading.Timer(self._launch_timeout, self._launch_expired)
        watchdog.daemon = True
        watchdog.start()
        try:
            super()._post_launch()
        finally:
            watchdog.cancel()
            watchdog.join()
        if self.launch_timed_out:
            raise QEMUMachineError(
                f'no QMP greeting within {self._launch_timeout} s')
        if self._qmp_connection is not None:
            self._qmp.settimeout(self._command_timeout)

    def _hard_shutdown(self) -> None:
        popen = self._popen
        if not self._user_killed and popen is not None:
            try:
                popen.wait(timeout=self._exit_grace)
            except subprocess.TimeoutExpired:
                pass
        super()._hard_shutdown()


class MachineProcess:
    """
    One QEMU machine in its own process, controlled over QMP.

    :param binary: the QEMU system emulator to run.
    :param args: QEMU command-line arguments.  The QMP monitor and
        ``-display none`` are added by the harness.
    :param name: name for logs and the QMP client; not passed to QEMU.
    :param command_timeout: seconds to wait for one QMP response.
    :param launch_timeout: seconds to wait for the QMP greeting.
    :param shutdown_timeout: seconds to wait for a graceful exit before
        the process is killed.
    :param exit_grace: seconds to wait for a process that is exiting to
        be reaped, after its QMP link fails.
    :param exit_with_parent: pass ``-run-with exit-with-parent=on`` where
        QEMU supports it; `start` must then run on the main thread.

    Use as a context manager to start the process on entry and stop it
    on exit::

        with MachineProcess(binary, ['-M', 'virt']) as machine:
            machine.command('query-status')
    """

    # pylint: disable=too-many-instance-attributes

    def __init__(self, binary: str, args: Sequence[str] = (), *,
                 name: Optional[str] = None,
                 command_timeout: Optional[float] = 30.0,
                 launch_timeout: float = 30.0,
                 shutdown_timeout: Optional[int] = 30,
                 exit_grace: float = 1.0,
                 exit_with_parent: bool = True):
        # pylint: disable=too-many-arguments
        self.binary = binary
        self.name = name or 'machine'
        self._file_name = re.sub(r'[^A-Za-z0-9_.-]', '_', self.name)[:64]
        self._args = list(args)
        self.exit_with_parent = exit_with_parent and EXIT_WITH_PARENT
        if self.exit_with_parent:
            self._args[:0] = ['-run-with', 'exit-with-parent=on']
        self._command_timeout = command_timeout
        self._launch_timeout = launch_timeout
        self._shutdown_timeout = shutdown_timeout
        self._exit_grace = exit_grace
        self._vm: Optional[_QMPMachine] = None
        self._tmpdir: Optional[str] = None
        self._pid: Optional[int] = None
        self._exitcode: Optional[int] = None
        self._output: Optional[str] = None
        self._stopped = False

    # Process state

    @property
    def args(self) -> List[str]:
        """The QEMU arguments, without the harness-managed QMP monitor."""
        return list(self._args)

    @property
    def pid(self) -> Optional[int]:
        """The child's PID once started; kept after it exits."""
        return self._pid

    @property
    def running(self) -> bool:
        """True while the child process is alive."""
        return self._vm is not None and self._vm.is_running()

    @property
    def exitcode(self) -> Optional[int]:
        """The exit status, negative for a signal; None while running."""
        if self._vm is not None:
            return self._vm.exitcode()
        return self._exitcode

    @property
    def output(self) -> Optional[str]:
        """The child's stdout and stderr, available once it is reaped."""
        return self._output

    # Lifecycle

    def _check_start(self) -> None:
        if self._vm is not None or self._stopped:
            raise MachineError(f'{self.name}: already started')
        loaded = loaded_extensions()
        if loaded:
            raise ExtensionLoadedError(
                f'{self.name}: the coordinator has loaded {", ".join(loaded)};'
                ' machines must be started from a process that never'
                ' imports the extension')
        if not self.exit_with_parent:
            return
        if threading.current_thread() is not threading.main_thread():
            raise MachineError(
                f'{self.name}: exit_with_parent needs start() on the main'
                ' thread (Linux ties it to the forking thread); start it'
                ' there or pass exit_with_parent=False')
        try:
            supported = supports_exit_with_parent(self.binary,
                                                  self._launch_timeout)
        except (OSError, subprocess.SubprocessError) as exc:
            self._stopped = True
            raise LaunchError(f'{self.name}: cannot run {self.binary}: {exc}',
                              None, self.binary, None) from exc
        if not supported:
            self._stopped = True
            raise LaunchError(
                f'{self.name}: {self.binary} has no -run-with'
                ' exit-with-parent (QEMU 10.2 or later); pass'
                ' exit_with_parent=False', None, self.binary, None)

    def start(self) -> 'MachineProcess':
        """Start the process and connect QMP; raise `LaunchError` on failure."""
        self._check_start()
        self._tmpdir = tempfile.mkdtemp(prefix=f'pyqemu-{self._file_name}-')
        vm = _QMPMachine(self.binary, self._args, name=self._file_name,
                         base_temp_dir=self._tmpdir, log_dir=self._tmpdir,
                         command_timeout=self._command_timeout,
                         launch_timeout=self._launch_timeout,
                         exit_grace=self._exit_grace)
        try:
            vm.launch()
        except (VMLaunchFailure, AbnormalShutdown) as exc:
            # launch() has reaped the process (killing it if its own
            # cleanup failed, which raises AbnormalShutdown).
            self._stopped = True
            self._exitcode = vm.exitcode()
            self._output = vm.get_log()
            self._remove_tmpdir()
            if vm.launch_timed_out:
                reason = (f'no QMP greeting within {self._launch_timeout} s,'
                          ' process killed')
            elif isinstance(exc, AbnormalShutdown):
                reason = 'failed, and its cleanup had to kill the process'
            else:
                cause = exc.__cause__ or exc.__context__
                reason = (f'{type(cause).__name__}: {cause}' if cause
                          else 'failed')
            raise LaunchError(f'{self.name}: launch {reason}', self._exitcode,
                              vm.command_line, self._output) from exc
        self._vm = vm
        self._pid = vm.get_pid()
        LOG.debug('%s: started pid %s', self.name, self._pid)
        return self

    def stop(self) -> Optional[int]:
        """
        Stop the process and return its exit status.

        If it is still running, ask it to quit over QMP and wait.  If
        that fails and the process is still alive, kill it and raise
        `MachineError`; if it exited on its own meanwhile, return its
        status.  If it had already exited, only reap it.  The process
        is reaped in every case.  Stopping a machine that was never
        started returns None.
        """
        vm = self._vm
        if vm is None:
            return self._exitcode
        self._vm = None
        self._stopped = True
        try:
            if vm.exitcode() is None:
                vm.shutdown(timeout=self._shutdown_timeout)
            else:
                self._reap_exited(vm)
        except AbnormalShutdown as exc:
            code = vm.exitcode()
            if code is None or code == -signal.SIGKILL:
                raise MachineError(
                    f'{self.name}: graceful shutdown failed, process killed'
                ) from exc
            # It exited by itself (e.g. a guest or HMP quit) as quit was
            # being sent: an exit, not a failed shutdown.
            LOG.debug('%s: exited with %s while being stopped', self.name,
                      code, exc_info=True)
        finally:
            self._finish(vm)
        return self._exitcode

    def kill(self) -> Optional[int]:
        """Kill the process with SIGKILL, reap it and return its status."""
        vm = self._vm
        if vm is None:
            return self._exitcode
        self._vm = None
        self._stopped = True
        try:
            vm.kill()
        finally:
            self._finish(vm)
        return self._exitcode

    def __enter__(self) -> 'MachineProcess':
        if self._vm is None:
            self.start()
        return self

    def __exit__(self, exc_type: Optional[Type[BaseException]],
                 exc_val: Optional[BaseException],
                 exc_tb: Optional[TracebackType]) -> None:
        try:
            self.stop()
        except MachineError:
            if exc_type is None:
                raise
            # Do not mask the exception that is already propagating.
            LOG.warning('%s: error while stopping', self.name, exc_info=True)

    def _finish(self, vm: QEMUMachine) -> None:
        self._exitcode = vm.exitcode()
        self._output = vm.get_log()
        self._remove_tmpdir()
        LOG.debug('%s: pid %s exited with %s', self.name, self._pid,
                  self._exitcode)

    def _remove_tmpdir(self) -> None:
        if self._tmpdir is not None:
            shutil.rmtree(self._tmpdir, ignore_errors=True)
            self._tmpdir = None

    def _reap_exited(self, vm: QEMUMachine) -> None:
        # The process has exited, so no quit is sent.  Closing the QMP
        # link may still fail (e.g. ConnectionResetError after a crash);
        # QEMUMachine reports that as AbnormalShutdown, but the process
        # is already gone and its cleanup has run, so it is not an error.
        try:
            vm.wait(timeout=self._shutdown_timeout)
        except AbnormalShutdown:
            LOG.debug('%s: QMP link closed uncleanly after exit', self.name,
                      exc_info=True)

    # Control link

    def command(self, cmd: str,
                arguments: Optional[Dict[str, Any]] = None) -> Any:
        """
        Run one QMP command and return its ``return`` value.

        Raises `CommandError` for an error response, `MachineExited`
        (after reaping) if the process has exited, and `MachineError`
        if the QMP link failed or timed out while the process is alive.
        """
        vm = self._vm
        if vm is None:
            raise MachineError(f'{self.name}: not running')
        try:
            response = vm.qmp(cmd, args_dict=arguments or {})
        except asyncio.TimeoutError as exc:
            # No answer, but the link is up: do not add a grace period.
            if vm.exitcode() is not None:
                self._raise_exited(exc)
            raise MachineError(
                f'{self.name}: no QMP response to {cmd} within'
                f' {self._command_timeout} s') from exc
        except (QMPError, QEMUMachineError, EOFError, OSError) as exc:
            # The link broke: the process is most likely exiting.
            if self._wait_exit(vm):
                self._raise_exited(exc)
            raise MachineError(
                f'{self.name}: QMP {cmd} failed: {type(exc).__name__}: {exc}'
            ) from exc
        if 'error' in response:
            raise CommandError(cmd, response['error'])
        return response['return']

    def hmp(self, command_line: str) -> str:
        """Run one HMP command through QMP and return its output."""
        result = self.command('human-monitor-command',
                              {'command-line': command_line})
        return str(result)

    def _raise_exited(self, exc: BaseException) -> None:
        self.stop()
        raise MachineExited(
            f'{self.name}: process exited with {self._exitcode}',
            self._exitcode, self._output) from exc

    def _wait_exit(self, vm: QEMUMachine) -> bool:
        deadline = time.monotonic() + self._exit_grace
        while vm.exitcode() is None:
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.02)
        return True
