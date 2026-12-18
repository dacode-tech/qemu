#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# The RTC policy of a composition (U48, D5): pyqemu.rtc.RTCPolicy and
# its rtc= plumbing through Machine.local and Machine.spawn
# (.agents/knowledge/patterns/synchronization-design.md section 5).
#
# - the policy itself: modes, epoch forms, offsets, the range QEMU's
#   -rtc base= takes, immutability, and its -rtc argument;
# - validation before launch: a bad policy or rtc= value never starts a
#   child;
# - emulated (default): a guest PL031 starts at epoch + offset_s (a
#   non-zero offset), advances with the virtual clock only (it stops
#   with the VM) and is not the host clock;
# - reset: QMP system_reset of a spawned machine and Machine.reset of a
#   local one keep the RTC on the emulated timeline;
# - restart: a new spawn with the same policy starts at epoch +
#   offset_s again, and a captured default epoch is identical for every
#   peer of one policy object;
# - host: the RTC follows the host UTC clock, also with the VM stopped.
#
# The guest RTC is read as the PL031 RTCDR over HMP xp, as
# test_isolation.py does.  Host-time checks use tolerances, never the
# current date.  Machine.local() initializes QEMU in its process, once,
# so the local scenario runs in a fresh child process; this process is
# the coordinator of the spawned machines and never imports the
# extension.
#
# Two ways to run it, with the build tree's pyvenv; on an ASan/UBSan
# build, preload the runtime and set the halt options as
# tests/pyqemu/meson.build does (the children inherit them):
#
#   LD_PRELOAD=$(cc -print-file-name=libasan.so) \
#   ASAN_OPTIONS=detect_leaks=0:abort_on_error=1 \
#   UBSAN_OPTIONS=halt_on_error=1:print_stacktrace=1 \
#   PYQEMU_PKGDIR=<build>/pyqemu \
#       <build>/pyvenv/bin/python3 -m pytest tests/pyqemu/test_rtc.py
#
# or without pytest, as the meson "pyqemu" suite does:
#
#   <build>/pyvenv/bin/python3 tests/pyqemu/test_rtc.py \
#       --pkgdir <build>/pyqemu [--module qemu._qemu_arm]
#
# Without PYQEMU_PKGDIR (or --pkgdir) the machine scenarios skip; a
# non-Arm module skips them too (exit 77 without pytest).

import argparse
import datetime
import json
import os
import re
import subprocess
import sys
import time
import traceback

try:
    import pytest
except ImportError:  # the meson run
    pytest = None

PKGDIR = os.environ.get('PYQEMU_PKGDIR')
MODULE = os.environ.get('PYQEMU_MODULE', 'qemu._qemu_arm')
TESTS = os.path.dirname(os.path.abspath(__file__))
SRCROOT = os.path.dirname(os.path.dirname(TESTS))
for _path in (SRCROOT, os.path.join(SRCROOT, 'python')):
    if _path not in sys.path:
        sys.path.append(_path)

# pylint: disable=wrong-import-position
import rtc_build as rb  # noqa: E402
from pyqemu import rtc as prtc  # noqa: E402  (pure Python)
from pyqemu.rtc import RTCPolicy  # noqa: E402

# 2000-01-01T00:00:00Z plus one hour: a fixed, non-zero initial offset
EPOCH = '2000-01-01'
EPOCH_S = 946684800
OFFSET_S = 3600
START = EPOCH_S + OFFSET_S
# Seconds of slack for the launch, the QMP round trips and the
# rounding of a whole-second RTC against the host clock.
SLACK = 3
YEAR = 365 * 86400

SANITIZER_REPORTS = ('ERROR: AddressSanitizer', 'ERROR: LeakSanitizer',
                     'runtime error:')


def _target():
    return MODULE.split('_qemu_', 1)[-1]


def _skip_reason():
    if not PKGDIR:
        return 'PYQEMU_PKGDIR (the <build>/pyqemu directory) is not set'
    if _target() not in ('arm', 'aarch64'):
        return 'the scenarios use an Arm CPU'
    return None


def machine(fn):
    """Mark a scenario that launches a machine: skipped without a build
    tree or an Arm module, by pytest or by main()."""
    fn.machine = True
    if pytest is not None:
        fn = pytest.mark.skipif(_skip_reason() is not None,
                                reason=str(_skip_reason()))(fn)
    return fn


def board():
    # pylint: disable=import-outside-toplevel
    import pyqemu.board
    return pyqemu.board


def spawn(**opts):
    return board().Machine.spawn(_target(), 'rtc_build:pl031',
                                 pythonpath=[PKGDIR, TESTS], **opts)


def rtc(p):
    """The guest PL031 RTCDR over HMP xp: seconds from the Unix epoch."""
    out = p.qmp('human-monitor-command',
                **{'command-line': f'xp /1wx {rb.RTC_BASE:#x}'})
    m = re.search(r':\s*0x([0-9a-f]+)', out)
    assert m is not None, f'unexpected xp output {out!r}'
    return int(m.group(1), 16)


def wait_rtc(p, minimum, timeout=30):
    deadline = time.monotonic() + timeout
    value = rtc(p)
    while value < minimum:
        assert time.monotonic() < deadline, \
            f'the RTC did not reach {minimum} (at {value})'
        time.sleep(0.1)
        value = rtc(p)
    return value


def check_exit(p):
    assert p.exitcode == 0, p.output
    assert not any(r in (p.output or '') for r in SANITIZER_REPORTS), \
        p.output


def no_extension():
    assert not [n for n in sys.modules if n.startswith('qemu._qemu_')]


# --- The policy (pure Python) -----------------------------------------------

def test_policy_emulated():
    p = RTCPolicy(epoch=EPOCH, offset_s=OFFSET_S)
    assert (p.mode, p.epoch, p.epoch_source, p.offset_s, p.start) == (
        'emulated', EPOCH_S, 'configured', OFFSET_S, START)
    assert p.argument == 'base=2000-01-01T01:00:00,clock=vm'
    assert p.qemu_args() == ('-rtc', 'base=2000-01-01T01:00:00,clock=vm')
    assert p.start_datetime == datetime.datetime(
        2000, 1, 1, 1, tzinfo=datetime.timezone.utc)
    report = p.report()
    assert json.loads(json.dumps(report)) == report
    assert report == {'mode': 'emulated', 'epoch': EPOCH_S,
                      'epoch_source': 'configured', 'offset_s': OFFSET_S,
                      'start': START, 'start_iso': '2000-01-01T01:00:00',
                      'argument': 'base=2000-01-01T01:00:00,clock=vm'}
    # every epoch form names the same instant
    utc2 = datetime.timezone(datetime.timedelta(hours=2))
    for epoch in ('2000-01-01T00:00:00', '2000-01-01T00:00:00Z',
                  '2000-01-01Z', EPOCH_S,
                  datetime.datetime(2000, 1, 1, 2, tzinfo=utc2)):
        assert RTCPolicy(epoch=epoch, offset_s=OFFSET_S) == p, epoch
    assert hash(RTCPolicy(epoch=EPOCH_S, offset_s=OFFSET_S)) == hash(p)
    # signed values: a negative offset, an epoch before 1970
    assert RTCPolicy(epoch=EPOCH, offset_s=-86400).argument == \
        'base=1999-12-31T00:00:00,clock=vm'
    assert RTCPolicy(epoch=-86400).argument == \
        'base=1969-12-31T00:00:00,clock=vm'
    assert RTCPolicy(epoch=0, offset_s=-2).argument == \
        'base=1969-12-31T23:59:58,clock=vm'
    # the range ends
    assert RTCPolicy(epoch=prtc.MIN_START).argument == \
        'base=0001-01-01T00:00:00,clock=vm'
    assert RTCPolicy(epoch=prtc.MAX_START).argument == \
        'base=9999-12-31T23:59:59,clock=vm'
    # immutable, no instance dict
    for name in ('mode', 'epoch', 'offset_s', '_epoch', 'other'):
        try:
            setattr(p, name, 1)
        except AttributeError:
            pass
        else:
            raise AssertionError(f'{name} was set')
    # the spawned child's copy keeps the epoch and its source
    captured = RTCPolicy(offset_s=5)
    copy = RTCPolicy._from_config(  # pylint: disable=protected-access
        json.loads(json.dumps(captured._config())))  # noqa
    assert copy == captured and copy.argument == captured.argument
    assert copy.epoch_source == 'captured'


def test_policy_captured_and_host():
    before = int(time.time())
    p = RTCPolicy(offset_s=OFFSET_S)
    after = int(time.time())
    assert p.mode == 'emulated' and p.epoch_source == 'captured'
    assert before <= p.epoch <= after
    assert p.start == p.epoch + OFFSET_S
    # captured once: the policy does not move
    argument = p.argument
    time.sleep(1.1)
    assert p.argument == argument and p.start == p.epoch + OFFSET_S
    assert RTCPolicy().epoch_source == 'captured'
    assert RTCPolicy().argument.endswith(',clock=vm')

    h = RTCPolicy('host')
    assert (h.mode, h.epoch, h.epoch_source, h.offset_s, h.start,
            h.start_datetime) == ('host', None, None, 0, None, None)
    assert h.qemu_args() == ('-rtc', 'base=utc,clock=host')
    assert h.report()['argument'] == 'base=utc,clock=host'
    assert h == RTCPolicy(mode='host') and h != p


def test_policy_validation():
    naive = datetime.datetime(2000, 1, 1)
    fraction = datetime.datetime(2000, 1, 1, microsecond=5,
                                 tzinfo=datetime.timezone.utc)
    cases = [
        ({'mode': 'rt'}, ValueError),          # D5 Q9: not exposed
        ({'mode': 'vm'}, ValueError),
        ({'mode': 'HOST'}, ValueError),
        ({'mode': None}, TypeError),
        ({'mode': 1}, TypeError),
        ({'epoch': True}, TypeError),
        ({'epoch': 1.5}, TypeError),
        ({'epoch': b'2000-01-01'}, TypeError),
        ({'epoch': [2000]}, TypeError),
        ({'epoch': 'utc'}, ValueError),         # per-peer base: refused
        ({'epoch': 'localtime'}, ValueError),
        ({'epoch': 'now'}, ValueError),
        ({'epoch': ''}, ValueError),
        ({'epoch': '2000-1-1'}, ValueError),
        ({'epoch': '2000-01-01T00:00'}, ValueError),
        ({'epoch': '2000-01-01 00:00:00'}, ValueError),
        ({'epoch': '2000-01-01T00:00:00+02:00'}, ValueError),
        ({'epoch': '2000-01-01T00:00:00.5'}, ValueError),
        ({'epoch': '2000-02-30'}, ValueError),
        ({'epoch': '2000-13-01'}, ValueError),
        ({'epoch': '2000-01-01T24:00:00'}, ValueError),
        ({'epoch': '0000-01-01'}, ValueError),
        ({'epoch': naive}, ValueError),
        ({'epoch': fraction}, ValueError),
        ({'epoch': EPOCH, 'offset_s': 1.0}, TypeError),
        ({'epoch': EPOCH, 'offset_s': '3600'}, TypeError),
        ({'epoch': EPOCH, 'offset_s': True}, TypeError),
        ({'epoch': EPOCH, 'offset_s': None}, TypeError),
        ({'offset_s': 2.5}, TypeError),
        # outside QEMU's -rtc base= range, by the epoch or the offset
        ({'epoch': prtc.MAX_START + 1}, ValueError),
        ({'epoch': prtc.MIN_START - 1}, ValueError),
        ({'epoch': '9999-12-31T23:59:59', 'offset_s': 1}, ValueError),
        ({'epoch': '0001-01-01', 'offset_s': -1}, ValueError),
        ({'epoch': EPOCH, 'offset_s': 1 << 63}, ValueError),
        ({'offset_s': 1 << 40}, ValueError),
        # QEMU's datetime parser fails on this one second
        ({'epoch': -1}, ValueError),
        ({'epoch': 0, 'offset_s': -1}, ValueError),
        ({'epoch': '1969-12-31T23:59:59'}, ValueError),
        # host mode follows the host clock: no epoch, no offset
        ({'mode': 'host', 'epoch': EPOCH}, ValueError),
        ({'mode': 'host', 'epoch': 0}, ValueError),
        ({'mode': 'host', 'offset_s': 1}, ValueError),
        ({'mode': 'host', 'offset_s': 1.0}, TypeError),
    ]
    for kwargs, error in cases:
        try:
            RTCPolicy(**kwargs)
        except error:
            continue
        except Exception as exc:  # pylint: disable=broad-except
            raise AssertionError(f'{kwargs}: {type(exc).__name__}, '
                                 f'not {error.__name__}') from exc
        raise AssertionError(f'{kwargs}: no {error.__name__}')
    try:
        RTCPolicy('emulated', EPOCH, 0, 1)  # pylint: disable=E1121
    except TypeError:
        pass
    else:
        raise AssertionError('a fourth argument was accepted')


def test_struct_tm():
    tm = {'tm_year': 100, 'tm_mon': 0, 'tm_mday': 1, 'tm_hour': 1,
          'tm_min': 2, 'tm_sec': 3}
    assert prtc.struct_tm_to_datetime(tm) == datetime.datetime(
        2000, 1, 1, 1, 2, 3, tzinfo=datetime.timezone.utc)
    # SpawnedMachine.rtc_time reads such a property over qom-get
    b = board()
    sm = object.__new__(b.SpawnedMachine)
    calls = []

    def qmp(command, **arguments):
        calls.append((command, arguments))
        return tm

    sm.qmp = qmp
    assert sm.rtc_time() == datetime.datetime(
        2000, 1, 1, 1, 2, 3, tzinfo=datetime.timezone.utc)
    assert sm.rtc_time('/machine/unattached/rtc', 'date').year == 2000
    assert calls == [('qom-get', {'path': '/machine',
                                  'property': 'rtc-time'}),
                     ('qom-get', {'path': '/machine/unattached/rtc',
                                  'property': 'date'})]


def test_validation_before_launch():
    # No child is started for a bad rtc=: Popen fails the test if it is
    # reached, and the coordinator never imports the extension.
    b = board()
    real = b.subprocess.Popen

    def popen(*args, **kwargs):
        raise AssertionError(f'a child was launched: {args}')

    b.subprocess.Popen = popen
    try:
        for value, error in (('emulated', TypeError), ('host', TypeError),
                             ({'mode': 'host'}, TypeError),
                             (0, TypeError), (True, TypeError)):
            try:
                b.Machine.spawn('arm', 'rtc_build:pl031', rtc=value)
            except error:
                pass
            else:
                raise AssertionError(f'rtc={value!r} accepted')
            try:
                b.Machine.local('arm', lambda m: None, datadir=TESTS,
                                rtc=value)
            except error:
                pass
            else:
                raise AssertionError(f'local rtc={value!r} accepted')
        try:
            b.Machine.spawn('arm', 'rtc_build:pl031', rtc=RTCPolicy(),
                            rtc_base='2000-01-01')
        except ValueError:
            pass
        else:
            raise AssertionError('an unknown option was accepted')
    finally:
        b.subprocess.Popen = real
    no_extension()


# --- Machines --------------------------------------------------------------

@machine
def test_emulated_spawn_reset():
    policy = RTCPolicy(epoch=EPOCH, offset_s=OFFSET_S)
    begin = time.monotonic()
    with spawn(rtc=policy) as p:
        assert p.rtc is policy
        first = rtc(p)
        # the run starts at epoch + offset_s at virtual time 0, far
        # from the host clock
        assert START <= first <= START + (time.monotonic() - begin) + 1
        assert abs(time.time() - first) > 10 * YEAR
        # it advances with the virtual clock ...
        wait_rtc(p, first + 2)
        # ... and only with it: a stopped VM stops the RTC
        assert p.qmp('stop') == {}
        frozen = rtc(p)
        time.sleep(1.5)
        assert rtc(p) == frozen
        assert p.qmp('cont') == {}
        wait_rtc(p, frozen + 1)
        # a machine reset keeps the emulated timeline: no rewind to the
        # start, no jump to the host date
        before = rtc(p)
        mark = time.monotonic()
        p.qmp('system_reset')
        after = rtc(p)
        assert before <= after <= before + (time.monotonic() - mark) + 1, \
            (before, after)
        assert p.qmp('query-status')['status'] == 'running'
        later = wait_rtc(p, after + 1)
        assert later - START <= time.monotonic() - begin + 1
        # a reset of a stopped VM, too
        assert p.qmp('stop') == {}
        before = rtc(p)
        p.qmp('system_reset')
        assert rtc(p) == before
        assert p.qmp('cont') == {}
        # a PL031 has no struct tm property to read the RTC from
        try:
            p.rtc_time()
        except board().CommandError:
            pass
        else:
            raise AssertionError('rtc-time on a pyqemu-board')
        last = rtc(p)
    check_exit(p)

    # A restart (a new run, or a reconnected peer) with the same policy
    # starts at epoch + offset_s again.
    assert last >= START + 4
    begin = time.monotonic()
    with spawn(rtc=policy) as p:
        again = rtc(p)
        assert START <= again <= START + (time.monotonic() - begin) + 1
        assert again < last
    check_exit(p)
    no_extension()


@machine
def test_captured_epoch_shared():
    # One default policy, captured once: both peers get the identical
    # explicit base, and the guest RTC is at that base + offset_s, not
    # at the host time of either peer's launch.
    policy = RTCPolicy(offset_s=OFFSET_S)
    time.sleep(1.1)
    begin = time.monotonic()
    with spawn(rtc=policy) as a, spawn(rtc=policy) as b:
        assert a.rtc.argument == b.rtc.argument == policy.argument
        assert policy.argument == \
            f'base={policy.report()["start_iso"]},clock=vm'
        for p in (a, b):
            value = rtc(p)
            # (a host-clock RTC would read about policy.epoch)
            assert policy.start <= value <= \
                policy.start + (time.monotonic() - begin) + 1, value
        # the default for a spawn without rtc= is its own captured
        # emulated policy
        with spawn() as c:
            assert c.rtc.mode == 'emulated'
            assert c.rtc.epoch_source == 'captured'
            assert c.rtc.offset_s == 0
            assert c.rtc.argument.endswith(',clock=vm')
            assert c.rtc.epoch >= policy.epoch + 1
        check_exit(c)
    check_exit(a)
    check_exit(b)
    no_extension()


@machine
def test_range_ends_launch():
    # The ends of the accepted range are launch arguments QEMU takes
    # (it exits on a base it cannot parse).  A PL031 keeps 32 bits.
    for start in (prtc.MIN_START, prtc.MAX_START):
        policy = RTCPolicy(epoch=start)
        with spawn(rtc=policy) as p:
            assert p.qmp('query-status')['status'] == 'running'
            assert rtc(p) - (start & 0xffffffff) & 0xffffffff <= 30
        check_exit(p)


@machine
def test_host_spawn():
    with spawn(rtc=RTCPolicy('host')) as p:
        assert p.rtc.argument == 'base=utc,clock=host'
        assert abs(rtc(p) - time.time()) <= SLACK
        # the host clock runs on with the VM stopped
        assert p.qmp('stop') == {}
        stopped = rtc(p)
        time.sleep(2.1)
        value = rtc(p)
        assert value >= stopped + 1
        assert abs(value - time.time()) <= SLACK
        p.qmp('system_reset')
        assert abs(rtc(p) - time.time()) <= SLACK
    check_exit(p)


LOCAL = r'''
import json, sys
import rtc_build as rb
from pyqemu.board import Machine
from pyqemu.rtc import RTCPolicy


def word(m):
    return int.from_bytes(m.memory.read(rb.RTC_BASE, 4), 'little')


out = {}
policy = RTCPolicy(epoch=sys.argv[1], offset_s=int(sys.argv[2]))
with Machine.local(sys.argv[3], rb.pl031, rtc=policy) as m:
    out['report'] = m.rtc.report()
    out['initial'] = word(m)
    m.reset()
    out['reset'] = word(m)
    m.reset()
    out['reset2'] = word(m)
print(json.dumps(out))
'''


@machine
def test_local_reset():
    # Machine.local with rtc= and Machine.reset with the VM stopped: the
    # virtual clock stands at 0, so the RTC stays exactly at the start.
    env = dict(os.environ)
    env['PYTHONPATH'] = os.pathsep.join([PKGDIR, SRCROOT, TESTS])
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    proc = subprocess.run([sys.executable, '-c', LOCAL, EPOCH,
                           str(OFFSET_S), _target()],
                          env=env, cwd=PKGDIR, check=False,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    assert not any(r in proc.stderr for r in SANITIZER_REPORTS), proc.stderr
    out = json.loads(proc.stdout.splitlines()[-1])
    assert out['report']['argument'] == 'base=2000-01-01T01:00:00,clock=vm'
    assert (out['initial'], out['reset'], out['reset2']) == (START,) * 3


# --- Without pytest (the meson suite) --------------------------------------

def main():
    global PKGDIR, MODULE  # pylint: disable=global-statement
    parser = argparse.ArgumentParser()
    parser.add_argument('--pkgdir', default=PKGDIR)
    parser.add_argument('--module', default=MODULE)
    args = parser.parse_args()
    PKGDIR, MODULE = args.pkgdir, args.module
    reason = _skip_reason()
    tests = [(name, fn) for name, fn in sorted(globals().items())
             if name.startswith('test_') and callable(fn)]
    failed = 0
    for name, fn in tests:
        if getattr(fn, 'machine', False) and reason:
            print(f'SKIP {name}: {reason}')
            continue
        try:
            fn()
            print(f'PASS {name}')
        except Exception:  # pylint: disable=broad-except
            failed += 1
            print(f'FAIL {name}')
            traceback.print_exc()
    if failed:
        return 1
    return 77 if reason else 0


if __name__ == '__main__':
    sys.exit(main())
