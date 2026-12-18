#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# The virtual-clock hook for lockstep grant boundaries (U216,
# .agents/knowledge/patterns/virtual-clock-hook.md): the core guard of
# QEMU_CLOCK_VIRTUAL under icount (T9: budget and warp stop at the
# horizon with no boundary timer, unchanged without a horizon; a timer
# armed while parked neither fires nor re-enables the clock, Q8 (a))
# and the C side of the pyqemu-vclock object: parks at each horizon
# within 2^shift ns, with instruction counts that match the ledger
# (T1), re-parks after a foreign resume or a reset without a new
# WAITING (T5), a grant between the boundary and the park resumes
# without a WAITING (T6), the attach validation, the failures (a grant
# of 0, a horizon overflow, a full queue) and detach/release.  The
# Python time adapter, the launcher validation and the link are U47's.
#
# Each scenario runs a pyqemu-board machine in a fresh child process
# (Machine.local initializes QEMU once per process) under
# -icount shift=3,sleep=off; a driver thread uses the any-thread calls
# of _VClock while the main thread runs the main loop, and ends the
# run with SIGTERM.  Run it as tests/pyqemu/test_peripheral.py, with
# PYQEMU_PKGDIR set for pytest or without pytest:
#
#   <build>/pyvenv/bin/python3 tests/pyqemu/test_vclock.py \
#       --pkgdir <build>/pyqemu [--module qemu._qemu_arm]

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import traceback

try:
    import pytest
except ImportError:  # the meson run
    pytest = None

PKGDIR = os.environ.get('PYQEMU_PKGDIR')
MODULE = os.environ.get('PYQEMU_MODULE', 'qemu._qemu_arm')
TESTS = os.path.dirname(os.path.abspath(__file__))
SRCROOT = os.path.dirname(os.path.dirname(TESTS))

SHIFT = 3
UNIT = 1 << SHIFT
INT64_MAX = (1 << 63) - 1


def _target():
    return MODULE.split('_qemu_', 1)[-1]


def _skip_reason():
    if not PKGDIR:
        return 'PYQEMU_PKGDIR (the <build>/pyqemu directory) is not set'
    if _target() not in ('arm', 'aarch64'):
        return 'the scenarios use an Arm CPU'
    return None


if pytest is not None:
    machine = pytest.mark.skipif(_skip_reason() is not None,
                                 reason=str(_skip_reason()))
else:
    def machine(fn):
        fn.machine = True
        return fn

SANITIZER_REPORTS = ('ERROR: AddressSanitizer', 'ERROR: LeakSanitizer',
                     'runtime error:')

PREAMBLE = r'''
import json, os, select, signal, struct, sys, threading, time
from pyqemu.board import Machine
target = sys.argv[1]
out = {}
CPU = 'cortex-a15-arm-cpu'
INT64_MAX = (1 << 63) - 1
# A32 at 0: "b ." forever, one instruction per iteration
BUSY = struct.pack('<I', 0xeafffffe)
# A32 at 0: CNTP_TVAL = 1000 ticks (16 us at 62.5 MHz), CNTP_CTL =
# enable, then "wfi; b wfi"; the timer's line is not connected, so the
# vCPU idles for good and only the warp moves the clock
WFI = struct.pack('<7I', 0xe30003e8, 0xe3400000, 0xee0e0f12, 0xe3a00001,
                  0xee0e0f32, 0xe320f003, 0xeafffffd)


def local(program, icount='shift=3,sleep=off'):
    def build(m):
        m.add_cpu(CPU)
        m.add_ram('sram', 0, 0x1_0000)
        m.memory.write(0, program)
    args = ['-icount', icount] if icount else []
    return Machine._local(target, build, {}, args)


def cpu_time():
    import resource
    r = resource.getrusage(resource.RUSAGE_SELF)
    return r.ru_utime + r.ru_stime


def err(fn, *args):
    try:
        fn(*args)
    except Exception as e:
        return [type(e).__name__, str(e)]
    return 'ok'


def wait_for(vc, pred, timeout=60):
    """The first snapshot that satisfies pred; polls the wake fd."""
    fd = vc.wake_fd()
    deadline = time.monotonic() + timeout
    while True:
        vc.wake_clear()
        s = vc.snapshot()
        if pred(s):
            return s
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError(f'no matching state: {s}')
        select.select([fd], [], [], min(left, 0.05))


def stable_now(now, settle=0.3, timeout=60):
    """QEMU_CLOCK_VIRTUAL once it stopped moving for settle seconds."""
    deadline = time.monotonic() + timeout
    last = now()
    while time.monotonic() < deadline:
        time.sleep(settle)
        cur = now()
        if cur == last:
            return cur
        last = cur
    raise TimeoutError(f'the clock kept moving: {last}')


def drive(m, fn):
    """Run fn() on a driver thread during m.run(), then SIGTERM."""
    def body():
        try:
            fn()
        except BaseException as e:
            import traceback
            out['error'] = traceback.format_exc()
        finally:
            os.kill(os.getpid(), signal.SIGTERM)
    t = threading.Thread(target=body, daemon=True)
    t.start()
    out['status'] = m.run()
    t.join(30)
    out['joined'] = not t.is_alive()


def finish(m, vc=None):
    ext = m._ext
    if vc is not None:
        vc.detach()
        vc.detach()
        out['after_detach'] = [vc.snapshot()['state'],
                               ext._icount_time_horizon() == INT64_MAX,
                               vc.post_grant(1000), vc._test_inject('probe')]
        out['reattach'] = err(ext._vclock_attach, m.handle)
        vc.release()
        out['released'] = [vc.released, err(vc.snapshot)[0]]
    m.close()
    print(json.dumps(out))
'''


def child_env():
    env = dict(os.environ)
    env['PYTHONPATH'] = os.pathsep.join([PKGDIR, SRCROOT, TESTS])
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    return env


def run_child(body, timeout=240):
    proc = subprocess.run([sys.executable, '-c', PREAMBLE + body, _target()],
                          env=child_env(), cwd=PKGDIR, check=False,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, timeout=timeout)
    assert proc.returncode == 0, (
        f'child exited with {proc.returncode}:\n{proc.stderr}')
    assert not any(r in proc.stderr for r in SANITIZER_REPORTS), (
        f'a sanitizer reported an error:\n{proc.stderr}')
    out = json.loads(proc.stdout.splitlines()[-1])
    out['_stderr'] = proc.stderr
    assert 'error' not in out, out['error']
    return out


def check_run(out):
    assert out['status'] == 0
    assert out['joined'] is True


def check_detached(out):
    assert out['after_detach'] == ['detached', True, False, False]
    assert out['reattach'][0] == 'QEMUError'
    assert 'already has a virtual-clock hook' in out['reattach'][1]
    assert out['released'] == [True, 'ValueError']


# --- T9: the core guard alone (no pyqemu-vclock, no boundary timer) --------

@machine
def test_guard_budget():
    # A busy guest stops within one instruction of the horizon; the
    # vCPU keeps a zero budget (it spins) until the run ends.
    out = run_child(r'''
H = 1_000_000
m = local(BUSY)
ext = m._ext
out['default'] = ext._icount_time_horizon()
ext._icount_set_time_horizon(H)
out['set'] = ext._icount_time_horizon()
drive(m, lambda: out.update(now=stable_now(ext._virtual_clock_now)))
ext._icount_set_time_horizon(INT64_MAX)
out['cleared'] = ext._icount_time_horizon()
finish(m)
''')
    check_run(out)
    assert out['default'] == INT64_MAX
    assert out['set'] == 1_000_000
    assert 1_000_000 <= out['now'] < 1_000_000 + UNIT
    assert out['cleared'] == INT64_MAX


@machine
def test_guard_unset_unchanged():
    # Control: without a horizon the same guest runs past it.
    out = run_child(r'''
m = local(BUSY)
ext = m._ext


def scenario():
    deadline = time.monotonic() + 60
    while ext._virtual_clock_now() < 10_000_000:
        if time.monotonic() > deadline:
            raise TimeoutError('the clock did not move')
        time.sleep(0.05)
    out['now'] = ext._virtual_clock_now()


out['default'] = ext._icount_time_horizon()
drive(m, scenario)
finish(m)
''')
    check_run(out)
    assert out['default'] == INT64_MAX
    assert out['now'] >= 10_000_000


@machine
def test_guard_warp():
    # An idle guest with a virtual timer before the horizon: the warp
    # reaches the timer, then the horizon exactly (the timer's next
    # deadline is far past it), and never crosses it.
    out = run_child(r'''
H = 1_000_000
m = local(WFI)
ext = m._ext
ext._icount_set_time_horizon(H)
drive(m, lambda: out.update(now=stable_now(ext._virtual_clock_now)))
finish(m)
''')
    check_run(out)
    assert out['now'] == 1_000_000
    assert 'icount sleep disabled and no active timers' not in out['_stderr']


# --- The pyqemu-vclock object ----------------------------------------------

@machine
def test_validation():
    # Attach re-checks the icount mode (U47 validates before launch):
    # no icount, sleep=on, shift=auto,sleep=off (which QEMU accepts,
    # virtual-clock-hook.md section 11), align=on (sleep=on by default;
    # QEMU itself refuses align=on,sleep=off) and record/replay are
    # refused.
    rrdir = tempfile.mkdtemp(prefix='pyqemu-vclock-rr-')
    rrfile = os.path.join(rrdir, 'rr.bin')
    try:
        for icount, want in ((None, 'fixed shift'),
                             ('shift=3', 'sleep=off'),
                             ('shift=auto,sleep=off', 'fixed shift'),
                             ('shift=3,align=on', 'sleep=off'),
                             ('shift=3,sleep=off,rr=record,rrfile=' +
                              rrfile, 'record/replay')):
            out = run_child(r'''
m = local(BUSY, icount=%r)
ext = m._ext
out['attach'] = err(ext._vclock_attach, m.handle)
out['guard'] = ext._icount_time_horizon()
m.close()
print(json.dumps(out))
''' % icount)
            assert out['attach'][0] == 'QEMUError', (icount, out['attach'])
            assert want in out['attach'][1], (icount, out['attach'])
            assert out['guard'] == INT64_MAX
    finally:
        shutil.rmtree(rrdir, ignore_errors=True)


@machine
def test_parks_at_each_horizon():
    # T1 (C side): no instruction before the first grant; each park is
    # at the horizon within one instruction, and the instruction count
    # matches the ledger; queued grants accumulate into one park.
    out = run_child(r'''
m = local(BUSY)
ext = m._ext
vc = ext._vclock_attach(m.handle)
out['attached'] = vc.snapshot()
out['twice'] = err(ext._vclock_attach, m.handle)
parks = []


def scenario():
    s = wait_for(vc, lambda s: s['state'] == 'waiting')
    parks.append(s)
    out['now_waiting'] = vc.now()
    for i, grant in enumerate([100_000, 33_333, 7, 250_001, 1]):
        assert vc.post_grant(grant)
        s = wait_for(vc, lambda s, n=i + 2: s['state'] == 'waiting' and
                     s['waits'] == n)
        parks.append(s)
    # three grants posted back to back: the main loop may apply them
    # together (one park) or apart (a park at an intermediate horizon
    # when the host preempts this thread); either way one ledger, and
    # the last park accounts for all of them
    for grant in (10_000, 20_000, 30_001):
        assert vc.post_grant(grant)
    s = wait_for(vc, lambda s: s['state'] == 'waiting' and
                 s['wait_grants'] == 8)
    parks.append(s)
    out['now_last'] = vc.now()


drive(m, scenario)
out['parks'] = parks
finish(m, vc)
''')
    check_run(out)
    a = out['attached']
    assert a['state'] == 'running' and a['shift'] == SHIFT
    assert a['horizon_ns'] == a['claim_vtime_ns'] == a['guard_ns']
    assert a['waits'] == 0 and a['wait_vtime_ns'] == -1
    assert out['twice'][0] == 'QEMUError'
    parks = out['parks']
    first = parks[0]
    assert first['wait_vtime_ns'] == a['claim_vtime_ns']
    assert first['wait_icount'] == a['claim_icount']
    assert out['now_waiting'] == first['wait_vtime_ns']
    for s in parks:
        h = s['horizon_ns']
        assert h == a['claim_vtime_ns'] + s['ledger_ns']
        assert s['guard_ns'] == h
        assert s["wait_grants"] == s["grants"], (s, parks)
        assert h <= s['wait_vtime_ns'] < h + UNIT
        # busy guest, no warp: virtual time is the instruction count
        insns = s['wait_icount'] - a['claim_icount']
        assert insns * UNIT == s['wait_vtime_ns'] - a['claim_vtime_ns']
        assert s['ledger_ns'] <= insns * UNIT < s['ledger_ns'] + UNIT
        assert s['fail_reason'] == ''
    assert [s['waits'] for s in parks[:-1]] == [1, 2, 3, 4, 5, 6]
    assert parks[-1]['waits'] in (7, 8, 9)
    assert parks[-1]['grants'] == 8
    assert parks[-1]['ledger_ns'] == 383_342 + 60_001
    assert out['now_last'] == parks[-1]['wait_vtime_ns']
    check_detached(out)


@machine
def test_idle_parks_at_horizon():
    # T4/T9 (C side): an idle guest warps exactly to the horizon; while
    # waiting, the timer past it neither moves the clock nor fires.
    out = run_child(r'''
m = local(WFI)
ext = m._ext
vc = ext._vclock_attach(m.handle)


def scenario():
    wait_for(vc, lambda s: s['state'] == 'waiting')
    assert vc.post_grant(1_000_000)
    out['park'] = wait_for(vc, lambda s: s['waits'] == 2)
    time.sleep(0.5)
    out['later'] = [vc.now(), vc.snapshot()]


drive(m, scenario)
finish(m, vc)
''')
    check_run(out)
    s = out['park']
    assert s['state'] == 'waiting'
    assert s['wait_vtime_ns'] == s['horizon_ns'] == \
        s['claim_vtime_ns'] + 1_000_000
    now, later = out['later']
    assert now == s['wait_vtime_ns']
    assert later['parks'] == s['parks'] and later['state'] == 'waiting'
    assert 'icount sleep disabled and no active timers' not in out['_stderr']
    check_detached(out)


@machine
def test_timer_while_waiting():
    # T9 / Q8 (a): a virtual timer armed at the WAITING instant does not
    # fire while waiting, also after queued vCPU work and a foreign
    # pause (the clock stays disabled, no spin, no warp), and fires on
    # the next grant before the first instruction.
    out = run_child(r'''
m = local(BUSY)
ext = m._ext
vc = ext._vclock_attach(m.handle)


def scenario():
    wait_for(vc, lambda s: s['state'] == 'waiting')
    assert vc.post_grant(50_000)
    w = wait_for(vc, lambda s: s['waits'] == 2)
    assert vc._test_inject('probe')
    # queued vCPU work and a foreign pause_all_vcpus() (vm_stop, the
    # reset path) while waiting.  Both wake the round-robin thread with
    # exit_request set (the TCG kick sets it), so without the guard's
    # third site the clock is re-enabled only if a loop-top clear
    # races ahead of the request (virtual-clock-hook.md 12.4): this is
    # a regression check of the parked state, not a deterministic
    # failure without the third site
    for i in range(20):
        assert vc._test_inject('kick')
        time.sleep(0.001)
    assert vc._test_inject('pause')
    time.sleep(0.2)
    cpu0 = cpu_time()
    time.sleep(0.5)
    out['during'] = [vc.now(), vc.snapshot(), cpu_time() - cpu0]
    out['w'] = w
    assert vc.post_grant(50_000)
    out['next'] = wait_for(vc, lambda s: s['waits'] == 3)


drive(m, scenario)
finish(m, vc)
''')
    check_run(out)
    w = out['w']
    now, during, cpu = out['during']
    assert cpu < 0.25, cpu              # parked: no spin
    assert during['probe_fires'] == 0
    assert now == w['wait_vtime_ns']
    assert during['state'] == 'waiting'
    assert during['parks'] == w['parks']
    assert during['wait_icount'] == w['wait_icount']
    nxt = out['next']
    assert nxt['probe_fires'] == 1
    assert nxt['probe_vtime_ns'] == w['wait_vtime_ns']
    assert nxt['probe_icount'] == w['wait_icount']
    assert nxt['horizon_ns'] <= nxt['wait_vtime_ns'] < \
        nxt['horizon_ns'] + UNIT
    check_detached(out)


@machine
def test_foreign_resume():
    # T5 (C side): resume_all_vcpus() and a system reset while waiting
    # execute no instruction and park again at the same instant, with
    # no new WAITING (waits unchanged, parks counted).
    out = run_child(r'''
m = local(BUSY)
ext = m._ext
vc = ext._vclock_attach(m.handle)
res = []


def scenario():
    wait_for(vc, lambda s: s['state'] == 'waiting')
    assert vc.post_grant(80_000)
    w = wait_for(vc, lambda s: s['waits'] == 2)
    res.append(w)
    for what in ('resume', 'reset', 'resume'):
        before = vc.snapshot()['parks']
        assert vc._test_inject(what)
        res.append(wait_for(vc, lambda s, b=before: s['parks'] > b and
                            s['state'] == 'waiting'))
    res.append(vc.now())
    assert vc.post_grant(80_000)
    res.append(wait_for(vc, lambda s: s['waits'] == 3))


drive(m, scenario)
out['res'] = res
finish(m, vc)
''')
    check_run(out)
    w, *again, now, nxt = out['res']
    for s in again:
        assert s['waits'] == w['waits'] == 2
        assert s['wait_vtime_ns'] == w['wait_vtime_ns']
        assert s['wait_icount'] == w['wait_icount']
        assert s['horizon_ns'] == w['horizon_ns']
    assert [s['parks'] for s in again] == [w['parks'] + 1, w['parks'] + 2,
                                           w['parks'] + 3]
    assert now == w['wait_vtime_ns']
    assert nxt['state'] == 'waiting' and nxt['fail_reason'] == ''
    assert nxt['horizon_ns'] <= nxt['wait_vtime_ns'] < \
        nxt['horizon_ns'] + UNIT


@machine
def test_grant_while_parking():
    # T6 (C side): a grant applied between the boundary and the park
    # raises the horizon and re-arms the boundary but not the guard;
    # the park then resumes without a WAITING or a failure.
    out = run_child(r'''
m = local(BUSY)
ext = m._ext
vc = ext._vclock_attach(m.handle)


def scenario():
    w = wait_for(vc, lambda s: s['state'] == 'waiting')
    vc._test_hold_park(True)
    assert vc.post_grant(40_000)
    p = wait_for(vc, lambda s: s['state'] == 'parking')
    assert vc.post_grant(60_000)
    q = wait_for(vc, lambda s: s['grants'] == 2)
    time.sleep(0.3)
    out['held'] = [w, p, q, vc.now(), vc.snapshot()]
    vc._test_hold_park(False)
    out['next'] = wait_for(vc, lambda s: s['state'] == 'waiting')


drive(m, scenario)
finish(m, vc)
''')
    check_run(out)
    w, p, q, now, held = out['held']
    h1 = w['claim_vtime_ns'] + 40_000
    assert p['horizon_ns'] == p['guard_ns'] == h1
    assert q['state'] == 'parking'
    assert q['horizon_ns'] == h1 + 60_000
    assert q['guard_ns'] == h1          # not raised while parking
    assert h1 <= now < h1 + UNIT        # no warp or run past the guard
    assert held['state'] == 'parking' and held['waits'] == 1
    nxt = out['next']
    assert nxt['waits'] == 2            # no WAITING at h1
    assert nxt['fail_reason'] == ''
    h2 = h1 + 60_000
    assert nxt['horizon_ns'] == nxt['guard_ns'] == h2
    assert h2 <= nxt['wait_vtime_ns'] < h2 + UNIT
    check_detached(out)


@machine
def test_failures():
    # Section 7: a full queue, a grant of 0 and a horizon overflow fail
    # the object; the vCPUs stay paused at the last horizon, also after
    # a foreign resume (the hold re-arms the boundary).  The grants are
    # posted before run(), so no bottom half applies them early.  The
    # ceiling-invariant failure of park_bh shares the hold but cannot
    # be provoked without a fault in the guard; it is not tested.
    cases = (('[1] * 65', 'grants were posted'),
             ('[1000, 0]', 'a grant of 0 ns'),
             ('[1000, (1 << 64) - 1]', 'overflows the horizon'))
    for grants, want in cases:
        out = run_child(r'''
m = local(BUSY)
ext = m._ext
vc = ext._vclock_attach(m.handle)
out['posted'] = [vc.post_grant(g) for g in %s]


def scenario():
    out['failed'] = f = wait_for(vc, lambda s: s['state'] == 'failed' and
                                 s['fail_holds'] >= 1)
    holds = []
    # a foreign resume after the failure: the re-armed boundary fires
    # and the vCPUs are held again (no zero-budget spin, no run)
    for _ in range(2):
        before = vc.snapshot()['fail_holds']
        assert vc._test_inject('resume')
        holds.append(wait_for(vc, lambda s, b=before:
                              s['fail_holds'] > b)['fail_holds'] - before)
    time.sleep(0.2)
    cpu0 = cpu_time()
    time.sleep(0.5)
    out['later'] = [vc.now(), vc.snapshot(), cpu_time() - cpu0, holds]


drive(m, scenario)
finish(m, vc)
''' % grants)
        check_run(out)
        f = out['failed']
        assert want in f['fail_reason'], (grants, f)
        assert f['guard_ns'] == f['horizon_ns'] == f['claim_vtime_ns']
        assert f['grants'] == 0
        now, later, cpu, holds = out['later']
        assert f['claim_vtime_ns'] <= now < f['claim_vtime_ns'] + UNIT
        assert later['state'] == 'failed'
        assert later['fail_reason'] == f['fail_reason']
        assert all(h >= 1 for h in holds), holds
        assert cpu < 0.25, cpu          # held: no spin
        if grants == '[1] * 65':
            assert out['posted'] == [True] * 64 + [False]
        else:
            assert all(out['posted'])
        check_detached(out)


# --- Without pytest (the meson suite) --------------------------------------

def main():
    global PKGDIR, MODULE  # pylint: disable=global-statement
    parser = argparse.ArgumentParser()
    parser.add_argument('--pkgdir', default=PKGDIR)
    parser.add_argument('--module', default=MODULE)
    parser.add_argument('-k', dest='only', default=None)
    args = parser.parse_args()
    PKGDIR, MODULE = args.pkgdir, args.module
    reason = _skip_reason()
    tests = [(name, fn) for name, fn in sorted(globals().items())
             if name.startswith('test_') and callable(fn) and
             (args.only is None or args.only in name)]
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
