#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# pyqemu gdb endpoints and CPU clusters (D91, qemu:U490;
# .agents/knowledge/patterns/pyqemu-gdb.md section 7).  The debugger is
# tests/pyqemu/gdb_rsp.py, a small RSP client: no Arm gdb is needed.
#
# - pure Python (T1, T10 part): the gdb= spellings to the stub's device
#   string, the loopback default, the refusals (stdio, raw -gdb
#   strings, tcp::PORT, a remote host without allow_remote, a Unix path
#   outside a 0700 directory or over a non-socket), the launcher default
#   (PYQEMU_GDB, PYQEMU_GDB_WAIT, pyqemu --gdb/--gdb-wait) and an
#   explicit gdb= winning over it; GdbEndpoint immutable; the GD5 check
#   of a made chardev endpoint (_check_gdb_chardev, loopback TCP, 0700
#   Unix directory, unverifiable, allow_remote); a unix=True directory
#   removed when the launch fails early;
# - clusters (T12): add_cluster()/add_cpu(cluster=) argument checks,
#   the deferred realize (explicit and at the end of build), each
#   CPU's cluster_index and QOM path, two clusters of different CPU
#   types each running its own loop, an empty cluster at the end of
#   build failing the construction;
# - Machine.local (T2): two CPUs, gdb=True: the bound port, the
#   threads p1.1/p1.2 and the PC over RSP equal to CPU.register(15),
#   a TCP port in use as the local QEMUError, a machine without a CPU
#   as a clear ValueError, and the C guards of pyqemu_board_gdb_start()
#   (no such chardev, not a socket, a socket already attached to a
#   device) as QEMUError;
# - Machine.spawn: start stopped (T3, QMP cont and RSP continue), a
#   breakpoint (T4), all-stop interrupt, one-thread step and continue
#   (T5), two instances with distinct endpoints and independent stops
#   (T6), a Python peripheral's attrs.debug on an RSP read (T7), the
#   launcher default over a Unix socket in its 0700 directory, a
#   chardev:NAME endpoint, a missing chardev, a chardev already attached
#   to a UART and a port in use as LaunchError, a non-loopback or
#   non-0700 chardev refused in build (ConstructionError) unless
#   allow_remote (T10), teardown with a client attached (T9), cluster
#   inferiors over RSP (T13), and a lockstep peer stopped by gdb stalling
#   run_until() until it continues (T8, needs the protobuf runtime and
#   the link schema; skipped otherwise);
# - T11: a gdb m read of the 2-CPU DK2 GICD runs on the stub's main-loop
#   thread (current_cpu == NULL), warns once through U407's guard and
#   returns the distributor's reset values;
# - GD8: a static non-PIE marker program as hand-assembled A32 words at a
#   fixed address, a Z0 breakpoint on the marker, and the program's own
#   magic-register test: the breakpoint fires when the test sets the
#   magic in r1 over RSP (P) and not when it is absent.  The real DK2
#   Linux VA route (vmlinux symbols, Arm gdb) is manual, not run here;
# - SpawnedMachine.start_gdb() (D91 follow-up, user-approved 2027-01-01):
#   a stub started at run time on a gdb=False child (default TCP port 0,
#   an explicit Unix path in a 0700 directory, GdbEndpoint(unix=True)
#   whose directory is removed on close, and chardev:NAME), and its
#   refusals (wait=True, remote/stdio/raw, GD5 Unix and chardev with an
#   open or closed frontend, second call, launched with gdb=, CPU-less,
#   closed; a closed-frontend device is refused by the QOM walk
#   pre-check); with PYQEMU_GDB set a
#   CPU-less machine still raises ValueError naming gdb=False while an
#   explicit gdb=False builds (the launcher default stays strict; the
#   raw-QEMU U328 uplink child is not a pyqemu Machine).
#
# Run, with the build tree's pyvenv (on an ASan/UBSan build, with the
# environment of tests/pyqemu/meson.build):
#
#   <build>/pyvenv/bin/python3 tests/pyqemu/test_gdb.py \
#       --pkgdir <build>/pyqemu [--gendir <build>] [--module qemu._qemu_arm]
#
# Without --pkgdir (or PYQEMU_PKGDIR) only the pure-Python cases run.

import argparse
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
import traceback

PKGDIR = os.environ.get('PYQEMU_PKGDIR')
GENDIR = os.environ.get('PYQEMU_LINK_GENDIR')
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
from gdb_rsp import RSPClient, parse_thread, stop_thread  # noqa: E402
from pyqemu import LaunchError, MachineError  # noqa: E402
from pyqemu import board  # noqa: E402
from pyqemu.board import Device, GdbEndpoint  # noqa: E402
from pyqemu.peripheral import (AccessSize, MMIORegion,  # noqa: E402
                               Peripheral)

SANITIZER_REPORTS = ('ERROR: AddressSanitizer', 'ERROR: LeakSanitizer',
                     'runtime error:')

# The guest: one counting loop per CPU, position independent, at
# CODE + 0x100 * i with r0 = COUNTERS + 4 * i (set_reset_registers):
#   ldr r1, [r0]; add r1, r1, #1; str r1, [r0]; b <start>
LOOP = (0xe5901000, 0xe2811001, 0xe5801000, 0xeafffffb)
CODE = 0x0
COUNTERS = 0x8000
PC = 15
A7 = 'cortex-a7-arm-cpu'
R5 = 'cortex-r5f-arm-cpu'
# The peripheral guest: ldr r1, [r2]; str r1, [r0]; b <start>
PERIPH_LOOP = (0xe5921000, 0xe5801000, 0xeafffffc)
PERIPH = 0x4000_0000
# GD8: a static, non-PIE marker program (A32, fixed address CODE):
#   cmp r1, #0x5a            @ magic register r1
#   beq marker               @ 0x10 when r1 == MAGIC
#   b   start                @ else re-check
#   nop
#   marker: add r4, r4, #1
#   b   start
MARKER_PROG = (0xE351005A, 0x0A000001, 0xEAFFFFFC, 0xE1A00000,
               0xE2844001, 0xEAFFFFF9)
MARKER = CODE + 0x10
MAGIC = 0x5A
# T11: the DK2 GIC (a15mpcore_priv) and U407's once-only guard text
GIC_BASE = 0xA002_0000
GICD_WARNING = 'gic_get_current_cpu: no current CPU'


def _words(words):
    return b''.join(w.to_bytes(4, 'little') for w in words)


def _target():
    return MODULE.split('_qemu_', 1)[-1]


class Peek(Peripheral):
    """
    0x0 POP: a guest read returns the next value (side effect), a debug
    read only peeks at it; 0x4 the debug reads of POP; 0x8 the guest
    reads of POP.
    """

    REGIONS = (MMIORegion('regs', 0x10, valid=AccessSize(4, 4),
                          impl=AccessSize(4, 4)),)

    def __init__(self):
        self.value = 0
        self.debug_reads = 0
        self.guest_reads = 0

    def reset(self, kind):
        self.value = self.debug_reads = self.guest_reads = 0

    def read(self, region, offset, size, attrs):
        if offset == 0:
            if attrs.debug:
                self.debug_reads += 1
                return self.value
            self.guest_reads += 1
            self.value += 1
            return self.value
        if offset == 4:
            return self.debug_reads
        if offset == 8:
            return self.guest_reads
        return 0

    def write(self, region, offset, value, size, attrs):
        pass


def _loop_cpu(m, cpu, i):
    cpu.set_reset_registers({0: COUNTERS + 4 * i}, pc=CODE + 0x100 * i)


def _build_gicd(m):
    """T11: the DK2 IR over the synthetic SVD, as a spawn build hook."""
    # pylint: disable=import-outside-toplevel
    import stm32mp157_synth as synth
    from pyqemu.construct import IRBuilder
    from pyqemu.machines import stm32mp157c_dk2 as dk2
    IRBuilder(dk2.machine_ir(synth.svd(), strict_gates=False),
              warn=None)(m)


def _build(m, kind='smp', out=None, chardev=None, chardev_host=None,
           uart=False):
    """Spawned/local child build (module test_gdb)."""
    if kind == 'gicd':
        _build_gicd(m)
        return
    m.add_ram('ram', 0, 0x10000)
    if kind == 'nocpu':
        return
    if kind == 'guards':
        # the C guards of pyqemu_board_gdb_start(): a file chardev and a
        # socket chardev that a UART already uses
        _loop_cpu(m, m.add_cpu(A7), 0)
        m.add_chardev('log', 'file', path=out)
        dev = Device('pl011', chardev=m.add_chardev('busy', 'socket',
                                                    path=chardev))
        m.attach(dev, name='uart')
        dev.mmio[0].map(0x1000_0000)
        return
    if kind == 'periph':
        m.memory.write_rom(CODE, _words(PERIPH_LOOP))
        cpu = m.add_cpu(A7)
        cpu.set_reset_registers({0: COUNTERS, 2: PERIPH}, pc=CODE)
        dev = m.add_peripheral(Peek(), name='peek')
        dev.mmio[0].map(PERIPH)
        return
    if kind == 'marker':
        m.memory.write_rom(CODE, _words(MARKER_PROG))
        cpu = m.add_cpu(A7)
        cpu.set_reset_registers({1: 0}, pc=CODE)
        return
    if kind == 'virtserial':
        # a frontend attached with set_open=false: virtserialport on a
        # virtio-serial bus leaves frontend-open false (U498 review)
        m.memory.write_rom(CODE, _words(LOOP))
        cpu = m.add_cpu(A7)
        cpu.set_reset_registers({0: COUNTERS}, pc=CODE)
        m.add_chardev('dbg', 'socket', path=chardev)
        vio = Device('virtio-mmio')
        m.attach(vio, name='vio')
        vio.mmio[0].map(0x1000_0000)
        vs = Device('virtio-serial-device')
        m.attach(vs, bus=vio.bus('virtio-mmio-bus.0'))
        port = Device('virtserialport', chardev='dbg', nr=1)
        m.attach(port, bus=vs.bus('virtio-serial-bus.0'))
        return
    for i in range(2):
        m.memory.write_rom(CODE + 0x100 * i, _words(LOOP))
    if chardev is not None:
        chr_ = m.add_chardev('dbg', 'socket', path=chardev)
        if uart:
            # the endpoint's chardev already has a frontend
            dev = Device('pl011', chardev=chr_)
            m.attach(dev, name='uart')
            dev.mmio[0].map(0x1000_0000)
    if chardev_host is not None:
        m.add_chardev('dbg', 'socket', host=chardev_host, port=0)
    if kind == 'smp':
        for i in range(2):
            _loop_cpu(m, m.add_cpu(A7), i)
        return
    if kind == 'single':
        _loop_cpu(m, m.add_cpu(A7), 0)
        return
    if kind == 'empty-cluster':
        m.add_cpu(A7)
        m.add_cluster()
        return
    assert kind == 'clusters', kind
    a = m.add_cluster()
    b = m.add_cluster(3)
    c0 = m.add_cpu(A7, cluster=a)
    c1 = m.add_cpu(R5, cluster=b)
    before = [c0.index, c1.index, a.realized, b.realized]
    a.realize()
    b.realize()
    _loop_cpu(m, c0, 0)
    _loop_cpu(m, c1, 1)
    if out is not None:
        with open(out, 'w', encoding='utf-8') as f:
            json.dump({'before': before,
                       'cpus': [[c.index, c.path, c.cluster_index, c.type]
                                for c in (c0, c1)],
                       'clusters': [[c.id, c.path, len(c.cpus)]
                                    for c in m.clusters]}, f)


# Helpers


def raises(exc_type, fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except exc_type as exc:
        return exc
    raise AssertionError(f'{fn.__name__} did not raise {exc_type.__name__}')


def spawn(kind='smp', **opts):
    build_args = opts.pop('build_args', {})
    build_args['kind'] = kind
    return board.Machine.spawn(_target(), 'test_gdb:_build',
                               pythonpath=[PKGDIR, SRCROOT, TESTS],
                               build_args=build_args, **opts)


def xp(p, addr, n=1):
    out = p.qmp('human-monitor-command',
                **{'command-line': f'xp /{n}wx {addr:#x}'})
    words = [int(x, 16) for x in re.findall(r':\s*((?:0x[0-9a-f]+\s*)+)',
                                            out)[0].split()]
    assert len(words) == n, out
    return words


def status(p):
    return p.qmp('query-status')


def wait_for(cond, timeout=20.0, what='condition'):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return
        time.sleep(0.05)
    raise AssertionError(f'timed out waiting for {what}')


def check_output(p):
    assert not any(r in (p.output or '') for r in SANITIZER_REPORTS), \
        p.output


def connect(info):
    if info.tcp is not None:
        return RSPClient.tcp(*info.tcp)
    return RSPClient.unix(info.unix)


def run_local(script, *args, timeout=120):
    env = dict(os.environ)
    env['PYTHONPATH'] = os.pathsep.join([PKGDIR, SRCROOT, TESTS] + (
        [env['PYTHONPATH']] if env.get('PYTHONPATH') else []))
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    proc = subprocess.run([sys.executable, '-c', script, _target(), *args],
                          env=env, cwd=PKGDIR, check=False,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, timeout=timeout)
    assert not any(r in proc.stderr for r in SANITIZER_REPORTS), proc.stderr
    assert proc.returncode == 0, (
        f'child exited with {proc.returncode}:\n{proc.stderr}')
    return json.loads(proc.stdout.splitlines()[-1])


# T1, T10: options without QEMU


def _endpoint(value, env=None):
    old = {k: os.environ.pop(k, None) for k in (board.GDB_ENV,
                                                 board.GDB_WAIT_ENV)}
    try:
        os.environ.update(env or {})
        if value is _ABSENT:
            return board._gdb_endpoint(None, False)
        return board._gdb_endpoint(value, True)
    finally:
        for k in (board.GDB_ENV, board.GDB_WAIT_ENV):
            os.environ.pop(k, None)
            if old[k] is not None:
                os.environ[k] = old[k]


_ABSENT = object()


def test_options():
    """T1: spellings, defaults and refusals, before QEMU."""
    assert _endpoint(_ABSENT) is None
    assert _endpoint(None) is None and _endpoint(False) is None
    e = _endpoint(True)
    assert e.tcp == ('127.0.0.1', 0) and not e.wait, e
    assert e.device == 'tcp:127.0.0.1:0' and e.label == 'gdb'
    e = _endpoint('tcp:127.0.0.1:1234')
    assert e.device == 'tcp:127.0.0.1:1234', e
    e = _endpoint('tcp:[::1]:0')
    assert e.tcp == ('::1', 0) and e.device == 'tcp:[::1]:0', e
    assert _endpoint('tcp:localhost:5').tcp == ('localhost', 5)
    d = tempfile.mkdtemp(prefix='u490-')
    try:
        path = os.path.join(d, 'g.sock')
        e = _endpoint(f'unix:{path}')
        assert e.device == f'unix:{path},server=on,wait=off', e
        board._validate_local('qemu._qemu_arm', {'gdb': f'unix:{path}'},
                              resolve_datadir=False)
        # not a 0700 directory, or over a regular file
        os.chmod(d, 0o755)
        exc = raises(ValueError, board._validate_local, 'qemu._qemu_arm',
                     {'gdb': f'unix:{path}'}, resolve_datadir=False)
        assert '0700' in str(exc), exc
        os.chmod(d, 0o700)
        with open(path, 'w', encoding='utf-8'):
            pass
        exc = raises(ValueError, board._validate_local, 'qemu._qemu_arm',
                     {'gdb': f'unix:{path}'}, resolve_datadir=False)
        assert 'not a socket' in str(exc), exc
        raises(ValueError, board._validate_local, 'qemu._qemu_arm',
               {'gdb': f'unix:{d}/missing/g.sock'}, resolve_datadir=False)
    finally:
        shutil.rmtree(d, ignore_errors=True)
    e = _endpoint('chardev:dbg')
    assert e.device == 'chardev:dbg' and e.label == 'dbg', e
    for bad in ('stdio', 'tcp::1234', 'tcp:0.0.0.0:1', 'none', '1234',
                'tcp:127.0.0.1:1234,server=on', 'udp:127.0.0.1:1',
                'tcp:127.0.0.1:70000', 'unix:/a,b', 'chardev:1x',
                'chardev:pyqemu-qmp', '-gdb tcp::1234', 'tcp:example.com:1',
                ''):
        exc = raises(ValueError, _endpoint, bad)
        if bad == 'stdio':
            assert 'refused' in str(exc), exc
        if bad == 'tcp::1234':
            assert 'every interface' in str(exc), exc
        if bad == 'tcp:0.0.0.0:1':
            assert 'allow_remote' in str(exc), exc
    for bad in (1, 1.5, ('127.0.0.1', 1), b'tcp:127.0.0.1:1'):
        raises(TypeError, _endpoint, bad)
    # allow_remote only through GdbEndpoint
    e = GdbEndpoint(tcp=('0.0.0.0', 0), allow_remote=True)
    assert e.device == 'tcp:0.0.0.0:0'
    raises(ValueError, GdbEndpoint, tcp=('0.0.0.0', 0))
    raises(ValueError, GdbEndpoint, tcp=('', 0))
    raises(ValueError, GdbEndpoint)
    raises(ValueError, GdbEndpoint, tcp=('127.0.0.1', 0), unix='/x')
    raises(TypeError, GdbEndpoint, tcp=('127.0.0.1', 0), wait=1)
    raises(TypeError, GdbEndpoint, tcp=('127.0.0.1', True))
    w = GdbEndpoint(tcp=('127.0.0.1', 0), wait=True)
    assert _endpoint(w) is w
    # immutable once checked: a later change would bypass the checks
    for name, value in (('tcp', ('0.0.0.0', 0)), ('allow_remote', True),
                        ('unix', '/tmp/x'), ('_frozen', False)):
        raises(AttributeError, setattr, w, name, value)
    raises(AttributeError, delattr, w, 'tcp')
    assert w.tcp == ('127.0.0.1', 0) and not w.allow_remote
    # QEMU parses "unix:PATH,server=on": no ',', '=' or NUL in PATH
    for bad in ('/tmp/a=b/g.sock', '/tmp/g=1.sock', '/tmp/a,b',
                '/tmp/a\0b'):
        exc = raises(ValueError, GdbEndpoint, unix=bad)
        assert 'refused' in str(exc), exc
        raises(ValueError, _endpoint, f'unix:{bad}')
    assert GdbEndpoint._from_config(w._config()) == w
    # the launcher default, and an explicit gdb= winning over it
    e = _endpoint(_ABSENT, {board.GDB_ENV: 'tcp'})
    assert e.tcp == ('127.0.0.1', 0) and not e.wait, e
    e = _endpoint(_ABSENT, {board.GDB_ENV: 'tcp',
                            board.GDB_WAIT_ENV: '1'})
    assert e.wait, e
    e = _endpoint(_ABSENT, {board.GDB_ENV: 'unix'})
    assert e._auto and e.unix is None, e
    a, adir = e._resolve()
    b, bdir = e._resolve()
    try:
        assert a.unix != b.unix and adir != bdir, (a, b)
        assert stat.S_IMODE(os.stat(adir).st_mode) == 0o700
        assert a.device.startswith(f'unix:{adir}/'), a
    finally:
        os.rmdir(adir)
        os.rmdir(bdir)
    assert _endpoint(False, {board.GDB_ENV: 'tcp'}) is None
    assert _endpoint('tcp:127.0.0.1:7', {board.GDB_ENV: 'unix'}).tcp == \
        ('127.0.0.1', 7)
    raises(ValueError, _endpoint, _ABSENT, {board.GDB_ENV: 'stdio'})
    # the wait word is read only with a transport: a stray one is inert
    assert _endpoint(_ABSENT, {board.GDB_WAIT_ENV: 'maybe'}) is None
    exc = raises(ValueError, _endpoint, 'unix:')
    assert 'no path' in str(exc), exc
    raises(ValueError, _endpoint, _ABSENT, {board.GDB_ENV: 'tcp',
                                            board.GDB_WAIT_ENV: 'maybe'})
    # gdb is not an argv option: QEMU's -gdb would exit on a failure
    checked = board._validate_local('qemu._qemu_arm', {'gdb': True},
                                    resolve_datadir=False)
    assert '-gdb' not in checked['args'] and '-s' not in checked['args']
    assert checked['gdb'].tcp == ('127.0.0.1', 0)
    assert 'gdb' in board._LOCAL_OPTS and 'gdb' in board._SPAWN_OPTS


def test_launcher_flags():
    """GD1: pyqemu --gdb/--gdb-wait export the default transport."""
    from pyqemu import cli  # pylint: disable=import-outside-toplevel
    parsed = cli._parse_args(['--gdb', 'tcp', '--gdb-wait', 's.py', 'x'])
    assert parsed == ('s.py', ['x'], None, None, 'tcp', True), parsed
    parsed = cli._parse_args(['--gdb=unix', 's.py'])
    assert parsed[4:] == ('unix', False), parsed
    assert cli._parse_args(['s.py', '--gdb', 'tcp'])[1] == ['--gdb', 'tcp']
    raises(cli.LauncherError, cli._parse_args, ['--gdb', 'stdio', 's.py'])
    raises(cli.LauncherError, cli._parse_args, ['--gdb-wait', 's.py'])
    d = tempfile.mkdtemp(prefix='u490-')
    try:
        base = {'XDG_STATE_HOME': d}
        env = cli.launcher_env(d, 'arm', base, gdb='tcp', gdb_wait=True)
        assert env[cli.GDB_ENV] == 'tcp' and env[cli.GDB_WAIT_ENV] == '1'
        e = _endpoint(_ABSENT, {k: env[k] for k in (cli.GDB_ENV,
                                                     cli.GDB_WAIT_ENV)})
        assert e.tcp == ('127.0.0.1', 0) and e.wait, e
        env = cli.launcher_env(d, 'arm', base)
        assert cli.GDB_ENV not in env and cli.GDB_WAIT_ENV not in env
        raises(cli.LauncherError, cli.launcher_env, d, 'arm', base,
               gdb='udp')
    finally:
        shutil.rmtree(d, ignore_errors=True)
    assert cli.GDB_ENV == board.GDB_ENV
    assert cli.GDB_WAIT_ENV == board.GDB_WAIT_ENV
    assert '--gdb' in cli.USAGE


class _FakeChardev:
    """What _check_gdb_chardev reads of a Chardev."""

    def __init__(self, filename, host_path=None):
        self.name = 'dbg'
        self.filename = filename
        self.host_path = host_path

    def info(self):
        return board.ChardevInfo(self.name, self.filename)


def test_check_gdb_chardev():
    """GD5 on a made chardev: loopback TCP, a 0700 Unix directory."""
    check = board._check_gdb_chardev
    for host in ('127.0.0.1', '[::1]', 'localhost'):
        check(_FakeChardev(f'disconnected:tcp:{host}:4000,server=on'))
    exc = raises(ValueError, check,
                 _FakeChardev('disconnected:tcp:0.0.0.0:4000,server=on'))
    assert 'loopback' in str(exc) and 'allow_remote' in str(exc), exc
    exc = raises(ValueError, check, _FakeChardev('socket'))
    assert 'cannot verify' in str(exc), exc
    d = tempfile.mkdtemp(prefix='u490-')
    try:
        path = os.path.join(d, 'dbg.sock')
        check(_FakeChardev(f'disconnected:unix:{path},server=on', path))
        os.chmod(d, 0o750)
        exc = raises(ValueError, check, _FakeChardev(
            f'disconnected:unix:{path},server=on', path))
        assert '0700' in str(exc) and 'allow_remote' in str(exc), exc
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_gdb_dir_cleanup():
    """A unix=True directory is removed when the launch fails early."""
    state = tempfile.mkdtemp(prefix='u490-state-')
    old = os.environ.get('PYQEMU_STATE_DIR')
    os.environ['PYQEMU_STATE_DIR'] = state
    try:
        # local: the extension import fails after the endpoint resolved
        raises(ImportError, board.Machine.local, 'nosuchtarget',
               lambda m: None, datadir=state,
               gdb=GdbEndpoint(unix=True))
        assert os.listdir(state) == [], os.listdir(state)
        # spawn: the launch configuration is not JSON
        raises(TypeError, board.Machine.spawn, 'arm', 'x:y',
               build_args={'x': object()}, gdb=GdbEndpoint(unix=True))
        assert os.listdir(state) == [], os.listdir(state)
    finally:
        if old is None:
            os.environ.pop('PYQEMU_STATE_DIR', None)
        else:
            os.environ['PYQEMU_STATE_DIR'] = old
        shutil.rmtree(state, ignore_errors=True)


# T12: clusters

CLUSTER_API = r'''
import json, sys
import test_gdb
from pyqemu.board import Machine, Cluster, MAX_CLUSTERS
out = {}
def err(fn, *a, **kw):
    try:
        fn(*a, **kw)
    except Exception as e:
        return [type(e).__name__, str(e)]
    return None
def build(m):
    m.add_ram('ram', 0, 0x10000)
    out['max'] = MAX_CLUSTERS
    out['range'] = [err(m.add_cluster, MAX_CLUSTERS), err(m.add_cluster, -1),
                    err(m.add_cluster, True), err(m.add_cluster, '1')]
    a = m.add_cluster()
    b = m.add_cluster()
    out['ids'] = [a.id, b.id]
    out['dup'] = err(m.add_cluster, 0)
    out['bad_cluster'] = err(m.add_cpu, test_gdb.A7, cluster='x')
    out['empty'] = err(a.realize)
    c0 = m.add_cpu(test_gdb.A7, cluster=a)
    c1 = m.add_cpu(test_gdb.A7, cluster=a)
    out['unrealized'] = [c0.index, c0.path, a.realized]
    out['boot_before'] = err(c0.set_reset_registers, {0: 1})
    a.realize()
    out['again'] = err(a.realize)
    out['late'] = err(m.add_cpu, test_gdb.A7, cluster=a)
    out['realized'] = [c0.index, c1.index, c0.cluster_index, a.realized]
    m.add_cpu(test_gdb.R5, cluster=b)   # realized when build returns
    out['b_pending'] = b.realized
    loose = m.add_cpu(test_gdb.A7)
    out['loose'] = [loose.index, loose.path]
    out['smp'] = err(m.add_cpu, test_gdb.A7, cluster=b)
m = Machine.local(sys.argv[1], build, cpus=4)
out['cpus'] = [[c.index, c.path, c.cluster_index, c.type] for c in m.cpus]
out['clusters'] = [[c.id, c.path, c.realized, len(c.cpus)]
                   for c in m.clusters]
out['repr'] = repr(m.clusters[0])
m.close()
print(json.dumps(out))
'''


def test_cluster_api():
    """T12: add_cluster/add_cpu(cluster=) checks and deferred realize."""
    out = run_local(CLUSTER_API)
    assert out['max'] == 255
    assert [r[0] for r in out['range']] == ['ValueError', 'ValueError',
                                             'TypeError', 'TypeError'], out
    assert out['ids'] == [0, 1], out
    assert out['dup'][0] == 'ValueError', out
    assert out['bad_cluster'][0] == 'TypeError', out
    assert out['empty'][0] == 'ValueError' and 'no CPU' in out['empty'][1]
    assert out['unrealized'] == [-1, '/machine/cluster[0]/cpu[0]', False]
    assert out['boot_before'] is not None, out
    assert out['again'][0] == 'RuntimeError', out
    assert out['late'][0] == 'ValueError', out
    assert out['realized'] == [0, 1, 0, True], out
    assert out['b_pending'] is False, out
    assert out['loose'] == [2, '/machine/cpu[2]'], out
    assert out['smp'][0] == 'RuntimeError', out
    assert out['cpus'] == [
        [0, '/machine/cluster[0]/cpu[0]', 0, 'cortex-a7-arm-cpu'],
        [1, '/machine/cluster[0]/cpu[1]', 0, 'cortex-a7-arm-cpu'],
        [2, '/machine/cpu[2]', None, 'cortex-a7-arm-cpu'],
        [3, '/machine/cluster[1]/cpu[0]', 1, 'cortex-r5f-arm-cpu']], out
    assert out['clusters'] == [[0, '/machine/cluster[0]', True, 2],
                               [1, '/machine/cluster[1]', True, 1]], out
    assert out['repr'] == '<Cluster 0 2 CPUs realized>', out


test_cluster_api.machine = True


def test_cluster_run():
    """T12: two clusters of different CPU types each run their loop."""
    d = tempfile.mkdtemp(prefix='u490-')
    try:
        path = os.path.join(d, 'out.json')
        with spawn('clusters', cpus=2, build_args={'out': path}) as p:
            wait_for(lambda: all(xp(p, COUNTERS, 2)), what='both counters')
        assert p.exitcode == 0, p.output
        check_output(p)
        with open(path, encoding='utf-8') as f:
            out = json.load(f)
    finally:
        shutil.rmtree(d, ignore_errors=True)
    assert out['before'] == [-1, -1, False, False], out
    assert out['cpus'] == [
        [0, '/machine/cluster[0]/cpu[0]', 0, 'cortex-a7-arm-cpu'],
        [1, '/machine/cluster[3]/cpu[0]', 3, 'cortex-r5f-arm-cpu']], out
    assert out['clusters'] == [[0, '/machine/cluster[0]', 1],
                               [3, '/machine/cluster[3]', 1]], out


test_cluster_run.machine = True


def test_cluster_empty():
    """T12: an empty cluster at the end of build fails the construction."""
    exc = raises(board.ConstructionError, spawn, 'empty-cluster')
    assert exc.cause == 'ValueError', (exc, exc.output)
    assert 'no CPU' in str(exc), exc


test_cluster_empty.machine = True


# T2: Machine.local

LOCAL = r'''
import json, sys, threading
import test_gdb
from gdb_rsp import RSPClient
from pyqemu.board import Machine
out = {}
m = Machine.local(sys.argv[1], test_gdb._build, cpus=2, gdb=True)
info = m.gdb
out['info'] = [info.name, info.tcp, info.connected]
out['chardevs'] = sorted(m.chardevs)
def client():
    # not m.gdb here: the wrappers need the BQL, which the main loop holds
    try:
        with RSPClient.tcp(*info.tcp) as c:
            try:
                out['stop'] = c.handshake()
                out['threads'] = c.threads()
                pcs = []
                for t in out['threads']:
                    c.select(t)
                    pcs.append(c.register(test_gdb.PC))
                out['pcs'] = pcs
            finally:
                c.send('k')   # the stub requests the shutdown
    except Exception as e:
        out['error'] = repr(e)
t = threading.Thread(target=client)
t.start()
out['status'] = m.run()
t.join(30)
out['registers'] = [c.register(test_gdb.PC) for c in m.cpus]
m.close()
print(json.dumps(out))
'''

LOCAL_BUSY = r'''
import json, socket, sys
import test_gdb
from pyqemu.board import Machine
s = socket.socket()
s.bind(('127.0.0.1', 0))
s.listen()
port = s.getsockname()[1]
try:
    Machine.local(sys.argv[1], test_gdb._build, cpus=2,
                  gdb=f'tcp:127.0.0.1:{port}')
except Exception as e:
    print(json.dumps([type(e).__name__, type(e).__mro__[1].__name__,
                      str(e)]))
'''


def test_local():
    """T2: a local 2-CPU machine, port 0, threads and the PC over RSP."""
    out = run_local(LOCAL)
    assert 'error' not in out, out
    name, (host, port), connected = out['info']
    assert name == 'gdb' and host == '127.0.0.1' and port > 0, out
    assert connected is False, out
    assert out['chardevs'] == [], out
    assert out['stop'].startswith('T'), out
    assert out['threads'] == ['p01.01', 'p01.02'], out
    assert out['pcs'] == out['registers'], out
    assert out['status'] == 0, out


test_local.machine = True


NOCPU = r'''
import json, sys
import test_gdb
from pyqemu.board import Machine
try:
    Machine.local(sys.argv[1], lambda m: test_gdb._build(m, 'nocpu'),
                  gdb=True)
except Exception as e:
    print(json.dumps([type(e).__name__, str(e)]))
'''


def test_local_no_cpu():
    """A machine without a CPU and a gdb endpoint: a clear ValueError."""
    out = run_local(NOCPU)
    assert out[0] == 'ValueError', out
    assert 'no CPU' in out[1] and 'gdb=False' in out[1], out


test_local_no_cpu.machine = True


NOCPU_ENV = r'''
import json, os, sys
import test_gdb
from pyqemu import board
from pyqemu.board import Machine
os.environ[board.GDB_ENV] = 'tcp'
os.environ[board.GDB_WAIT_ENV] = '1'
mode = sys.argv[2]
out = {}
if mode in ('local', 'local_false'):
    kw = {} if mode == 'local' else {'gdb': False}
    try:
        m = Machine.local(sys.argv[1],
                          lambda m: test_gdb._build(m, 'nocpu'), **kw)
    except Exception as e:
        out['error'] = [type(e).__name__, str(e)]
    else:
        out['gdb'] = [m.gdb is None, m.gdb_endpoint is None]
        m.close()
else:
    kw = {} if mode == 'spawn' else {'gdb': False}
    try:
        p = Machine.spawn(sys.argv[1], 'test_gdb:_build',
                          build_args={'kind': 'nocpu'}, **kw)
    except Exception as e:
        out['error'] = [type(e).__name__, str(e)]
    else:
        out['gdb'] = [p.gdb is None, p.gdb_endpoint is None]
        p.close()
print(json.dumps(out))
'''


def test_no_cpu_launcher_env():
    """The launcher --gdb default stays strict for a CPU-less machine."""
    for mode in ('local', 'spawn'):
        out = run_local(NOCPU_ENV, mode)
        assert out['error'][0] == ('ValueError' if mode == 'local'
                                   else 'LaunchError'), out
        assert 'no CPU' in out['error'][1] and \
            'gdb=False' in out['error'][1], out
    for mode in ('local_false', 'spawn_false'):
        out = run_local(NOCPU_ENV, mode)
        assert out['gdb'] == [True, True], out


test_no_cpu_launcher_env.machine = True


GUARDS = r'''
import json, os, sys, tempfile
import test_gdb
from pyqemu.board import Machine
d = tempfile.mkdtemp(prefix='u490-')
os.chmod(d, 0o700)
out = {}
m = Machine.local(sys.argv[1], lambda m: test_gdb._build(
    m, 'guards', out=os.path.join(d, 'log'),
    chardev=os.path.join(d, 'busy.sock')))
for dev in ('chardev:nope', 'chardev:log', 'chardev:busy'):
    try:
        m._ext._gdb_start(dev)
        out[dev] = None
    except Exception as e:
        out[dev] = [type(e).__name__, str(e)]
m.close()
print(json.dumps(out))
'''


def test_chardev_guards():
    """The C guards of pyqemu_board_gdb_start(), reached directly."""
    out = run_local(GUARDS)
    assert out['chardev:nope'][0] == 'QEMUError', out
    assert "no chardev 'nope'" in out['chardev:nope'][1], out
    assert out['chardev:log'][0] == 'QEMUError', out
    assert 'not a socket' in out['chardev:log'][1], out
    assert out['chardev:busy'][0] == 'QEMUError', out
    assert 'already in use' in out['chardev:busy'][1], out


test_chardev_guards.machine = True


def test_local_port_busy():
    """T10: a TCP port in use is the local QEMUError, not an exit."""
    out = run_local(LOCAL_BUSY)
    assert out[0] == 'QEMUError', out
    assert 'gdbstub' in out[2], out


test_local_port_busy.machine = True


# T3-T7, T9, T10, T13: spawned machines


def test_wait_start():
    """T3: wait=True: stopped until QMP cont, or the debugger's continue."""
    with spawn(cpus=2, gdb=GdbEndpoint(tcp=('127.0.0.1', 0),
                                       wait=True)) as p:
        assert p.gdb_endpoint.wait
        st = status(p)
        assert st['running'] is False and st['status'] == 'prelaunch', st
        time.sleep(0.3)
        assert xp(p, COUNTERS, 2) == [0, 0]
        p.qmp('cont')
        wait_for(lambda: all(xp(p, COUNTERS, 2)), what='counters')
        assert status(p)['running'] is True
    assert p.exitcode == 0, p.output
    with spawn(cpus=2, gdb=GdbEndpoint(tcp=('127.0.0.1', 0),
                                       wait=True)) as p:
        with connect(p.gdb) as c:
            c.handshake()
            assert xp(p, COUNTERS, 2) == [0, 0]
            assert status(p)['running'] is False
            c.resume('vCont;c')
            wait_for(lambda: all(xp(p, COUNTERS, 2)), what='counters')
            assert status(p)['running'] is True
    assert p.exitcode == 0, p.output
    check_output(p)


test_wait_start.machine = True


def test_breakpoint_and_threads():
    """T4, T5: breakpoint, all-stop interrupt, one-thread step."""
    with spawn(cpus=2, gdb=GdbEndpoint(tcp=('127.0.0.1', 0),
                                       wait=True)) as p:
        info = p.gdb
        assert info.name == 'gdb' and info.tcp[1] > 0, info
        assert 'gdb' in p.chardevs()
        assert not any(k.startswith('#') for k in p.chardevs())
        with connect(info) as c:
            c.handshake()
            assert p.gdb.connected is True
            assert c.threads() == ['p01.01', 'p01.02']
            # T4: a breakpoint in CPU1's loop (cpu_index 1, thread 2)
            c.set_breakpoint(CODE + 0x100 + 4)
            c.resume('vCont;c')
            reply = c.wait_stop(20)
            assert reply.startswith('T05'), reply
            assert stop_thread(reply) == (1, 2), reply
            c.select('p1.2')
            assert c.register(PC) == CODE + 0x104
            c.remove_breakpoint(CODE + 0x100 + 4)
            assert status(p)['running'] is False
            # T5: continue both, then \x03 stops all (all-stop)
            c.resume('vCont;c')
            wait_for(lambda: all(xp(p, COUNTERS, 2)), what='counters')
            reply = c.interrupt(20)
            assert reply.startswith('T'), reply
            assert status(p)['running'] is False
            before = xp(p, COUNTERS, 2)
            time.sleep(0.2)
            assert xp(p, COUNTERS, 2) == before
            pcs = []
            for t in ('p1.1', 'p1.2'):
                c.select(t)
                pcs.append(c.register(PC))
            # step thread 2 only
            c.resume('vCont;s:p1.2')
            reply = c.wait_stop(20)
            assert stop_thread(reply) == (1, 2), reply
            after = []
            for t in ('p1.1', 'p1.2'):
                c.select(t)
                after.append(c.register(PC))
            assert after[0] == pcs[0], (pcs, after)
            assert after[1] != pcs[1], (pcs, after)
            # continue resumes both
            c.resume('vCont;c')
            wait_for(lambda: all(a > b for a, b in
                                 zip(xp(p, COUNTERS, 2), before)),
                     what='both counters to move')
    assert p.exitcode == 0, p.output
    check_output(p)


test_breakpoint_and_threads.machine = True


def test_two_instances():
    """T6: distinct endpoints, a gdb stop does not stop the other."""
    with spawn('single', gdb=True) as a, spawn('single', gdb=True) as b:
        assert a.gdb.tcp != b.gdb.tcp, (a.gdb, b.gdb)
        with connect(a.gdb) as c:
            c.handshake()     # the stub stops A on connect
            assert status(a)['running'] is False
            assert status(b)['running'] is True
            va, vb = xp(a, COUNTERS)[0], xp(b, COUNTERS)[0]
            time.sleep(0.2)
            assert xp(a, COUNTERS)[0] == va
            wait_for(lambda: xp(b, COUNTERS)[0] > vb, what='B to run')
            c.resume('vCont;c')
            wait_for(lambda: xp(a, COUNTERS)[0] > va, what='A to run')
    for p in (a, b):
        assert p.exitcode == 0, p.output
        check_output(p)


test_two_instances.machine = True


def test_debug_attrs():
    """T7: an RSP read reaches a Python peripheral with attrs.debug."""
    with spawn('periph', gdb=True) as p:
        wait_for(lambda: xp(p, COUNTERS)[0] > 0, what='guest reads')
        with connect(p.gdb) as c:
            c.handshake()
            guest = c.read_u32(PERIPH + 8)
            peek = c.read_u32(PERIPH)
            assert c.read_u32(PERIPH) == peek       # no side effect
            assert c.read_u32(PERIPH + 8) == guest  # not a guest read
            assert c.read_u32(PERIPH + 4) == 2
            # the guest's last pop, or the one before when it stopped
            # between its ldr and its str
            assert c.read_u32(COUNTERS) in (peek, peek - 1)
            c.resume('vCont;c')
            wait_for(lambda: xp(p, COUNTERS)[0] > peek, what='guest pops')
            c.interrupt(20)
            assert c.read_u32(PERIPH + 8) > guest
            assert c.read_u32(PERIPH + 4) == 2   # no new debug pop
    assert p.exitcode == 0, p.output
    check_output(p)


test_debug_attrs.machine = True


def test_unix_default_and_chardev():
    """GD1/GD2/GD5: the launcher default (unix), chardev:NAME."""
    old = {k: os.environ.get(k) for k in (board.GDB_ENV,
                                          board.GDB_WAIT_ENV)}
    os.environ[board.GDB_ENV] = 'unix'
    os.environ.pop(board.GDB_WAIT_ENV, None)
    try:
        with spawn('single') as p:
            path = p.gdb.unix
            assert path == p.gdb_endpoint.unix, (p.gdb, p.gdb_endpoint)
            rundir = os.path.dirname(path)
            assert stat.S_IMODE(os.stat(rundir).st_mode) == 0o700
            assert stat.S_ISSOCK(os.stat(path).st_mode)
            with connect(p.gdb) as c:
                assert c.handshake().startswith('T')
                assert c.threads() == ['p01.01']
        assert p.exitcode == 0, p.output
        assert not os.path.exists(rundir), rundir
        # explicit gdb=False wins over the default
        with spawn('single', gdb=False) as p:
            assert p.gdb is None and 'gdb' not in p.chardevs()
    finally:
        for k, v in old.items():
            os.environ.pop(k, None)
            if v is not None:
                os.environ[k] = v
    d = tempfile.mkdtemp(prefix='u490-')
    try:
        sock = os.path.join(d, 'dbg.sock')
        with spawn('single', gdb='chardev:dbg',
                   build_args={'chardev': sock}) as p:
            info = p.gdb
            assert info.name == 'dbg' and info.unix == sock, info
            with connect(info) as c:
                c.handshake()
                assert c.threads() == ['p01.01']
        assert p.exitcode == 0, p.output
        # a chardev that is not the build's socket: LaunchError (setup)
        exc = raises(LaunchError, spawn, 'single', gdb='chardev:nope')
        assert 'socket chardev' in str(exc), exc
        # a socket chardev that a UART already uses: the C guard, a
        # LaunchError (QEMU would abort on &error_abort otherwise)
        exc = raises(LaunchError, spawn, 'single', gdb='chardev:dbg',
                     build_args={'chardev': os.path.join(d, 'u.sock'),
                                 'uart': True})
        assert 'already in use' in str(exc), exc
        # GD5 for chardevs: a non-loopback TCP chardev or a Unix one
        # outside a 0700 directory is refused before it listens (the
        # build's add_chardev raises), unless allow_remote
        exc = raises(board.ConstructionError, spawn, 'single',
                     gdb='chardev:dbg',
                     build_args={'chardev_host': '0.0.0.0'})
        assert exc.cause == 'ValueError' and 'loopback' in str(exc), exc
        open_dir = os.path.join(d, 'open')
        os.mkdir(open_dir, 0o755)
        os.chmod(open_dir, 0o755)
        sock = os.path.join(open_dir, 'dbg.sock')
        exc = raises(board.ConstructionError, spawn, 'single',
                     gdb='chardev:dbg', build_args={'chardev': sock})
        assert exc.cause == 'ValueError' and '0700' in str(exc), exc
        with spawn('single', gdb=GdbEndpoint(chardev='dbg',
                                             allow_remote=True),
                   build_args={'chardev': sock}) as p:
            assert p.gdb.unix == sock, p.gdb
            with connect(p.gdb) as c:
                c.handshake()
                assert c.threads() == ['p01.01']
        assert p.exitcode == 0, p.output
    finally:
        shutil.rmtree(d, ignore_errors=True)


test_unix_default_and_chardev.machine = True


def test_failures():
    """T10: a port in use is LaunchError; a malformed one ValueError."""
    raises(ValueError, spawn, gdb='stdio')
    raises(ValueError, spawn, gdb='tcp::1234')
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    s.listen()
    try:
        port = s.getsockname()[1]
        exc = raises(LaunchError, spawn, 'single',
                     gdb=f'tcp:127.0.0.1:{port}')
        assert 'gdbstub' in str(exc), exc
    finally:
        s.close()


test_failures.machine = True


def test_teardown():
    """T9: close with a client attached: W or EOF, the child is gone."""
    p = spawn('single', gdb=GdbEndpoint(unix=True))
    rundir = os.path.dirname(p.gdb.unix)
    c = connect(p.gdb)
    try:
        c.handshake()
        pid = p.pid
        assert p.close() == 0, p.output
        try:
            reply = c.recv(10)
            assert reply.startswith('W'), reply
        except EOFError:
            pass
    finally:
        c.close()
    check_output(p)
    assert not os.path.exists(f'/proc/{pid}') or \
        open(f'/proc/{pid}/stat', encoding='ascii').read().split()[2] == 'Z'
    assert not os.path.exists(rundir), rundir


test_teardown.machine = True


def test_cluster_inferiors():
    """T13: each cluster is an inferior on the one endpoint."""
    with spawn('clusters', cpus=2,
               gdb=GdbEndpoint(tcp=('127.0.0.1', 0), wait=True)) as p:
        with connect(p.gdb) as c:
            c.handshake()
            assert [parse_thread(t) for t in c.threads()] == [(1, 1)]
            assert c.attach(4).startswith('T'), 'vAttach;4'
            threads = [parse_thread(t) for t in c.threads()]
            assert threads == [(1, 1), (4, 2)], threads
            extra = [c.thread_extra(t) for t in ('p1.1', 'p4.2')]
            # with more than one process the stub names the CPU's type
            # and its QOM path component (gdbstub.c, ThreadExtraInfo)
            assert extra[0].startswith('cortex-a7-arm-cpu cpu[0]'), extra
            assert extra[1].startswith('cortex-r5f-arm-cpu cpu[0]'), extra
            # a breakpoint in cluster 3's loop reports a p4. thread
            c.set_breakpoint(CODE + 0x100 + 4)
            c.resume('vCont;c')
            reply = c.wait_stop(20)
            assert stop_thread(reply) == (4, 2), reply
            c.select('p4.2')
            assert c.register(PC) == CODE + 0x104
    assert p.exitcode == 0, p.output
    check_output(p)


test_cluster_inferiors.machine = True


# SpawnedMachine.start_gdb() (D91 follow-up, user-approved 2027-01-01)


def test_start_gdb_default():
    """start_gdb(): TCP 127.0.0.1 port 0 on a gdb=False child."""
    with spawn('single', gdb=False) as p:
        assert p.gdb is None and p.gdb_endpoint is None
        ep = p.start_gdb()
        assert isinstance(ep, GdbEndpoint), ep
        assert ep.tcp is not None and ep.tcp[0] == '127.0.0.1', ep
        assert ep.tcp[1] > 0 and not ep.wait and not ep.allow_remote, ep
        assert p.gdb_endpoint == ep, (p.gdb_endpoint, ep)
        info = p.gdb
        assert info is not None and info.name == 'gdb', info
        assert info.tcp == ep.tcp, (info, ep)
        assert 'gdb' in p.chardevs()
        with connect(info) as c:
            assert c.handshake().startswith('T')
            assert c.threads() == ['p01.01']
            assert isinstance(c.register(PC), int)
            assert p.gdb.connected is True
            assert status(p)['running'] is False
            c.resume('vCont;c')
            wait_for(lambda: status(p)['running'] is True,
                     what='continue after connect')
    assert p.exitcode == 0, p.output
    check_output(p)


test_start_gdb_default.machine = True


def test_start_gdb_unix():
    """start_gdb(): an explicit 0700 Unix path and unix=True cleanup."""
    d = tempfile.mkdtemp(prefix='u498-')
    os.chmod(d, 0o700)
    try:
        path = os.path.join(d, 'g.sock')
        with spawn('single', gdb=False) as p:
            ep = p.start_gdb(f'unix:{path}')
            assert ep.unix == path and ep.tcp is None and \
                ep.chardev is None, ep
            assert p.gdb_endpoint == ep
            info = p.gdb
            assert info is not None and info.name == 'gdb', info
            assert info.unix == path, info
            with connect(info) as c:
                assert c.handshake().startswith('T')
                assert c.threads() == ['p01.01']
                assert isinstance(c.register(PC), int)
        assert p.exitcode == 0, p.output
        check_output(p)
        state = tempfile.mkdtemp(prefix='u498-state-')
        old = os.environ.get('PYQEMU_STATE_DIR')
        os.environ['PYQEMU_STATE_DIR'] = state
        try:
            with spawn('single', gdb=False) as p:
                ep = p.start_gdb(GdbEndpoint(unix=True))
                assert ep.unix is not None and ep.tcp is None, ep
                rundir = os.path.dirname(ep.unix)
                assert os.path.dirname(rundir) == state, (rundir, state)
                assert stat.S_IMODE(os.stat(rundir).st_mode) == 0o700
                assert stat.S_ISSOCK(os.stat(ep.unix).st_mode)
                assert p.gdb.unix == ep.unix and p.gdb_endpoint == ep
                with connect(p.gdb) as c:
                    assert c.handshake().startswith('T')
                    assert c.threads() == ['p01.01']
            assert p.exitcode == 0, p.output
            assert not os.path.exists(rundir), rundir
            check_output(p)
        finally:
            if old is None:
                os.environ.pop('PYQEMU_STATE_DIR', None)
            else:
                os.environ['PYQEMU_STATE_DIR'] = old
            shutil.rmtree(state, ignore_errors=True)
    finally:
        shutil.rmtree(d, ignore_errors=True)


test_start_gdb_unix.machine = True


def test_start_gdb_chardev():
    """start_gdb(): a socket chardev of the build and its GD5 rules."""
    d = tempfile.mkdtemp(prefix='u498-')
    try:
        os.chmod(d, 0o700)
        sock = os.path.join(d, 'dbg.sock')
        with spawn('single', gdb=False,
                   build_args={'chardev': sock}) as p:
            ep = p.start_gdb('chardev:dbg')
            assert ep.chardev == 'dbg' and ep.tcp is None and \
                ep.unix is None, ep
            assert p.gdb_endpoint == ep
            info = p.gdb
            assert info is not None and info.name == 'dbg', info
            assert info.unix == sock, info
            with connect(info) as c:
                assert c.handshake().startswith('T')
                assert c.threads() == ['p01.01']
        assert p.exitcode == 0, p.output
        check_output(p)
        open_dir = os.path.join(d, 'open')
        os.mkdir(open_dir, 0o755)
        os.chmod(open_dir, 0o755)
        sock2 = os.path.join(open_dir, 'dbg.sock')
        with spawn('single', gdb=False,
                   build_args={'chardev': sock2}) as p:
            exc = raises(ValueError, p.start_gdb, 'chardev:dbg')
            assert '0700' in str(exc), exc
            assert p.gdb is None and p.gdb_endpoint is None
            ep = p.start_gdb(GdbEndpoint(chardev='dbg',
                                         allow_remote=True))
            assert ep.chardev == 'dbg'
            with connect(p.gdb) as c:
                assert c.handshake().startswith('T')
                assert c.threads() == ['p01.01']
        assert p.exitcode == 0, p.output
        check_output(p)
        with spawn('guards', gdb=False,
                   build_args={'out': os.path.join(d, 'log'),
                               'chardev': sock}) as p:
            exc = raises(ValueError, p.start_gdb, 'chardev:busy')
            assert 'frontend' in str(exc) and 'in use' in str(exc), exc
            assert p.gdb is None and p.gdb_endpoint is None
            assert p.qmp('query-status')['status'] is not None
            exc = raises(ValueError, p.start_gdb, 'chardev:log')
            assert 'not a socket' in str(exc), exc
            exc = raises(ValueError, p.start_gdb, 'chardev:nope')
            assert 'no such chardev' in str(exc), exc
            ep = p.start_gdb()
            assert p.gdb_endpoint == ep and p.gdb.name == 'gdb'
        assert p.exitcode == 0, p.output
        check_output(p)
        with spawn('single', gdb=False,
                   build_args={'chardev_host': '0.0.0.0'}) as p:
            exc = raises(ValueError, p.start_gdb, 'chardev:dbg')
            assert 'loopback' in str(exc) and \
                'allow_remote' in str(exc), exc
            assert p.gdb is None
            ep = p.start_gdb(GdbEndpoint(chardev='dbg',
                                         allow_remote=True))
            assert ep.chardev == 'dbg'
            assert p.gdb is not None and p.gdb.tcp is not None and \
                p.gdb.tcp[1] > 0
        assert p.exitcode == 0, p.output
        check_output(p)
    finally:
        shutil.rmtree(d, ignore_errors=True)


test_start_gdb_chardev.machine = True


def test_start_gdb_closed_frontend():
    """start_gdb(): a closed-frontend device is refused by the QOM walk."""
    d = tempfile.mkdtemp(prefix='u498-')
    try:
        os.chmod(d, 0o700)
        sock = os.path.join(d, 'dbg.sock')
        with spawn('virtserial', gdb=False,
                   build_args={'chardev': sock}) as p:
            raw = {c['label']: c for c in p.qmp('query-chardev')}
            assert raw['dbg']['frontend-open'] is False, raw
            exc = raises(ValueError, p.start_gdb, 'chardev:dbg')
            assert 'frontend' in str(exc) and 'in use' in str(exc), exc
            assert p.gdb is None and p.gdb_endpoint is None
            # the refusal left the child alive and the stub unstarted:
            # a different endpoint starts afterwards
            assert p.qmp('query-status')['status'] is not None
            ep = p.start_gdb()
            assert p.gdb_endpoint == ep
            with connect(p.gdb) as c:
                assert c.handshake().startswith('T')
                assert c.threads() == ['p01.01']
        assert p.exitcode == 0, p.output
        check_output(p)
    finally:
        shutil.rmtree(d, ignore_errors=True)


test_start_gdb_closed_frontend.machine = True


def test_start_gdb_refusals():
    """start_gdb(): argument refusals, second call, gdb=, no CPU, closed."""
    d = tempfile.mkdtemp(prefix='u498-')
    try:
        os.chmod(d, 0o700)
        open_dir = os.path.join(d, 'open')
        os.mkdir(open_dir, 0o755)
        os.chmod(open_dir, 0o755)
        notsock = os.path.join(d, 'plain')
        with open(notsock, 'w', encoding='utf-8'):
            pass
        with spawn('single', gdb=False) as p:
            exc = raises(TypeError, p.start_gdb, False)
            assert 'False' in str(exc) and 'no endpoint' in str(exc), exc
            for bad in ('stdio', '-gdb tcp::1234', 'tcp::1234',
                        'tcp:0.0.0.0:1', 'none', '1234', ''):
                raises(ValueError, p.start_gdb, bad)
            exc = raises(ValueError, p.start_gdb,
                         GdbEndpoint(tcp=('127.0.0.1', 0), wait=True))
            assert 'wait' in str(exc), exc
            exc = raises(ValueError, p.start_gdb,
                         GdbEndpoint(unix=True, wait=True))
            assert 'wait' in str(exc), exc
            exc = raises(ValueError, p.start_gdb,
                         f'unix:{open_dir}/g.sock')
            assert '0700' in str(exc), exc
            exc = raises(ValueError, p.start_gdb, f'unix:{notsock}')
            assert 'not a socket' in str(exc), exc
            exc = raises(ValueError, p.start_gdb, 'chardev:nope')
            assert 'no such chardev' in str(exc), exc
            assert p.gdb is None and p.gdb_endpoint is None
            ep = p.start_gdb()
            assert p.gdb_endpoint == ep
            exc = raises(MachineError, p.start_gdb)
            assert 'already' in str(exc), exc
        assert p.exitcode == 0, p.output
        check_output(p)
        with spawn('single', gdb=True) as p:
            raises(MachineError, p.start_gdb)
        assert p.exitcode == 0, p.output
        check_output(p)
        with spawn('nocpu', gdb=False) as p:
            exc = raises(MachineError, p.start_gdb)
            assert 'without any CPU' in str(exc), exc
            assert p.gdb is None and p.gdb_endpoint is None
            assert 'gdb' not in p.chardevs()
            state = os.path.join(d, 'state')
            os.mkdir(state, 0o700)
            old = os.environ.get('PYQEMU_STATE_DIR')
            os.environ['PYQEMU_STATE_DIR'] = state
            try:
                exc = raises(MachineError, p.start_gdb,
                             GdbEndpoint(unix=True))
                assert 'without any CPU' in str(exc), exc
                assert os.listdir(state) == [], os.listdir(state)
            finally:
                if old is None:
                    os.environ.pop('PYQEMU_STATE_DIR', None)
                else:
                    os.environ['PYQEMU_STATE_DIR'] = old
        assert p.exitcode == 0, p.output
        check_output(p)
        p = spawn('single', gdb=False)
        p.close()
        exc = raises(MachineError, p.start_gdb)
        assert 'not running' in str(exc), exc
    finally:
        shutil.rmtree(d, ignore_errors=True)


test_start_gdb_refusals.machine = True


# T11: GICD main-thread read over the stub


def _skip_dk2():
    if _target() != 'arm':
        return 'the DK2 IR is an arm-target machine'
    return None


def test_gicd_gdb_read():
    """T11: a gdb m read of the 2-CPU GICD warns once, no crash."""
    with spawn('gicd', cpus=2,
               gdb=GdbEndpoint(tcp=('127.0.0.1', 0), wait=True)) as p:
        with connect(p.gdb) as c:
            c.handshake()
            ctlr = c.read_u32(GIC_BASE + 0x1000)
            typer = c.read_u32(GIC_BASE + 0x1004)
            iidr = c.read_u32(GIC_BASE + 0x1008)
        assert typer & 0x1f == 7, hex(typer)       # 256 IRQs
        assert (typer >> 5) & 7 == 1, hex(typer)    # 2 CPUs
        assert iidr == 0x043b, hex(iidr)
        assert ctlr == 0, hex(ctlr)
    assert p.exitcode == 0, p.output
    check_output(p)
    assert p.output.count('warning: ' + GICD_WARNING) == 1, p.output
    assert p.output.count(GICD_WARNING) == 1, p.output


test_gicd_gdb_read.machine = True
test_gicd_gdb_read.skip = _skip_dk2


# GD8: static marker program, VA breakpoint, magic register


def test_marker_va_breakpoint():
    """GD8: a VA breakpoint fires only with the magic register value."""
    with spawn('marker', gdb=GdbEndpoint(tcp=('127.0.0.1', 0),
                                         wait=True)) as p:
        with connect(p.gdb) as c:
            c.handshake()
            assert c.threads() == ['p01.01']
            c.set_breakpoint(MARKER)
            # magic absent (r1 == 0): the program loops, never the marker
            c.resume('vCont;c')
            wait_for(lambda: status(p)['running'] is True, what='running')
            time.sleep(0.2)
            reply = c.interrupt(20)
            assert not reply.startswith('T05'), reply
            assert c.register(PC) != MARKER
            assert c.register(4) == 0
            # magic present: set r1 over RSP (P), the marker fires
            c.set_register(1, MAGIC)
            assert c.register(1) == MAGIC
            c.resume('vCont;c')
            reply = c.wait_stop(20)
            assert reply.startswith('T05'), reply
            assert c.register(PC) == MARKER
            assert c.register(4) == 0
            c.remove_breakpoint(MARKER)
    assert p.exitcode == 0, p.output
    check_output(p)


test_marker_va_breakpoint.machine = True


# T8: lockstep


def _lockstep_skip():
    reason = _skip_machine()
    if reason:
        return reason
    if not GENDIR:
        return 'PYQEMU_LINK_GENDIR (or --gendir) is not set'
    try:
        import google.protobuf  # noqa: F401 pylint: disable=W0611,C0415
        from pyqemu import link  # pylint: disable=import-outside-toplevel
        link.load_schema(GENDIR)
    except Exception as exc:  # pylint: disable=broad-except
        return f'no protobuf runtime or link schema: {exc}'
    return None


def test_lockstep_stall():
    """T8: a gdb-stopped lockstep peer stalls run_until until continued."""
    # pylint: disable=import-outside-toplevel
    from pyqemu import link
    from pyqemu.sync import SyncPolicy
    fails = []
    coord = link.Coordinator(sync=SyncPolicy(quantum_ns=100_000,
                                             claim_timeout_ms=10_000),
                             time_limit_ns=0, on_fail=fails.append)
    try:
        coord.declare('a', cpu_hz=125_000_000)
        coord.declare('b', cpu_hz=125_000_000)
        with spawn('single', link=coord, peer_id='a', gdb=True) as a, \
                spawn('single', link=coord, peer_id='b') as b:
            coord.run_until(1_000_000, 60)
            with connect(a.gdb) as c:
                c.handshake()          # stops A
                assert status(a)['running'] is False
                exc = raises(TimeoutError, coord.run_until, 2_000_000, 3)
                assert exc is not None
                c.resume('vCont;c')
                st = coord.run_until(2_000_000, 60)
                assert st['virtual_ns'] >= 2_000_000, st
            # the stall was a timeout, not a failure (closing the peers
            # below ends the run with a link DOWN)
            assert not fails, fails
        for p in (a, b):
            check_output(p)
    finally:
        coord.close()


test_lockstep_stall.machine = True
test_lockstep_stall.skip = _lockstep_skip


def test_lockstep_wait():
    """GD3 + lockstep: a wait=True peer holds the barrier until cont."""
    # pylint: disable=import-outside-toplevel
    from pyqemu import link
    from pyqemu.sync import SyncPolicy
    fails = []
    coord = link.Coordinator(sync=SyncPolicy(quantum_ns=100_000,
                                             claim_timeout_ms=10_000),
                             time_limit_ns=0, on_fail=fails.append)
    try:
        coord.declare('a', cpu_hz=125_000_000)
        with spawn('single', link=coord, peer_id='a',
                   gdb=GdbEndpoint(tcp=('127.0.0.1', 0), wait=True)) as a:
            raises(TimeoutError, coord.run_until, 1_000_000, 3)
            assert status(a)['running'] is False
            assert xp(a, COUNTERS)[0] == 0
            a.qmp('cont')
            st = coord.run_until(1_000_000, 60)
            assert st['virtual_ns'] >= 1_000_000, st
            assert xp(a, COUNTERS)[0] > 0
            assert not fails, fails
        check_output(a)
    finally:
        coord.close()


test_lockstep_wait.machine = True
test_lockstep_wait.skip = _lockstep_skip


def _skip_machine():
    if not PKGDIR:
        return 'PYQEMU_PKGDIR (the <build>/pyqemu directory) is not set'
    if _target() not in ('arm', 'aarch64'):
        return 'the scenarios use Arm CPUs'
    return None


def main():
    global PKGDIR, MODULE, GENDIR  # pylint: disable=global-statement
    parser = argparse.ArgumentParser()
    parser.add_argument('--pkgdir', default=PKGDIR)
    parser.add_argument('--gendir', default=GENDIR)
    parser.add_argument('--module', default=MODULE)
    parser.add_argument('-k', dest='only', default=None)
    args = parser.parse_args()
    PKGDIR, MODULE, GENDIR = args.pkgdir, args.module, args.gendir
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
            print(f'PASS {name}', flush=True)
        except Exception:  # pylint: disable=broad-except
            failed += 1
            print(f'FAIL {name}', flush=True)
            traceback.print_exc()
    if failed:
        return 1
    return 0 if ran else 77


if __name__ == '__main__':
    sys.exit(main())
