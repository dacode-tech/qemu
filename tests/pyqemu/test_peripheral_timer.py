#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# The virtual-clock timer of Python peripherals (U386): the pure-Python
# PeripheralHandle timer API (timer_mod_ns, timer_cancel,
# timer_deadline_ns), and, with a build tree, the pyqemu-peripheral's
# QEMU_CLOCK_VIRTUAL timer in a local machine whose guest idles in WFI:
#
# - the expiry runs timer_expired() as a callback (BQL and GIL, the
#   callback depth, handle.vtime_ns at or after the deadline), its IRQ
#   level is committed to a connected GPIO input and its re-arm is
#   committed after it, with no guest access to the peripheral;
# - a raising timer_expired() is recorded, the timer goes on;
# - a reset cancels the timer before reset() (which may re-arm);
# - except the machine-ready reset (U392): a timer requested in
#   realize(), in build after add_peripheral, or armed by a callback in
#   build survives it and fires at its deadline; reset() still cancels
#   or moves it there; a Device.reset in build and a later reset cancel
#   it; one still armed at the close is retired without an expiry;
# - a destroyed peripheral's armed timer never fires (no use after the
#   release, under ASan/UBSan), the close retires the rest;
# - a peripheral that never arms its timer is unchanged (nothing armed,
#   no expiry);
#
# once with the default TCG clock and once under icount (shift=0,
# sleep=off: the idle vCPU warps virtual time to the deadline).  Every
# machine runs in a fresh child process.
#
# Run (on an ASan/UBSan build, preload the runtime as
# tests/pyqemu/meson.build does):
#   <build>/pyvenv/bin/python3 tests/pyqemu/test_peripheral_timer.py \
#       --pkgdir <build>/pyqemu [--module qemu._qemu_arm]

import argparse
import json
import os
import subprocess
import sys
import traceback

PKGDIR = os.environ.get('PYQEMU_PKGDIR')
MODULE = os.environ.get('PYQEMU_MODULE', 'qemu._qemu_arm')
TESTS = os.path.dirname(os.path.abspath(__file__))
SRCROOT = os.path.dirname(os.path.dirname(TESTS))
if SRCROOT not in sys.path:
    sys.path.insert(0, SRCROOT)
sys.dont_write_bytecode = True

# pylint: disable=wrong-import-position
from pyqemu import peripheral as pp  # noqa: E402  (pure Python)

SANITIZER_REPORTS = ('ERROR: AddressSanitizer', 'ERROR: LeakSanitizer',
                     'runtime error:')


def _target():
    return MODULE.split('_qemu_', 1)[-1]


def _skip_reason():
    if not PKGDIR:
        return 'PYQEMU_PKGDIR (the <build>/pyqemu directory) is not set'
    if _target() not in ('arm', 'aarch64'):
        return 'the scenario uses an Arm CPU'
    return None


def raises(exc, fn, *args):
    try:
        fn(*args)
    except exc:
        return True
    return False


# --- pure Python ------------------------------------------------------------

def test_handle_timer_api():
    """The handle's timer request list, as the extension shares it."""
    h = pp.PeripheralHandle('t', 0, ())
    t = h._timer                       # pylint: disable=protected-access
    assert t == [False, None] and h.timer_deadline_ns is None
    h.timer_cancel()                   # nothing armed: no request
    assert t == [False, None]
    h.timer_mod_ns(1000)
    assert t == [True, 1000] and h.timer_deadline_ns == 1000
    t[0] = False                       # the extension committed it
    h.timer_mod_ns(1000)               # unchanged: no new request
    assert t == [False, 1000]
    h.timer_mod_ns(0)
    assert t == [True, 0]
    h.timer_cancel()
    assert t == [True, None] and h.timer_deadline_ns is None
    h.timer_mod_ns((1 << 63) - 1)
    for bad in (-1, 1 << 63):
        assert raises(ValueError, h.timer_mod_ns, bad)
    for bad in (1.5, '1', True, None):
        assert raises(TypeError, h.timer_mod_ns, bad)
    assert t[1] == (1 << 63) - 1
    # the base class's hook does nothing
    assert pp.Peripheral.timer_expired(object()) is None


# --- a local machine --------------------------------------------------------

CHILD = r'''
import json, os, signal, sys, threading, time
from pyqemu.board import *

target, icount = sys.argv[1], sys.argv[2] == 'icount'
CPU_TYPE = 'cortex-a15-arm-cpu'
# wfi; b .-4: the guest idles and never touches a peripheral
WFI = bytes.fromhex('03f020e3fdffffea')
PERIOD = 2_000_000          # ns of virtual time
FIRES = 6
out = {}


def region(name):
    return MMIORegion(name, 0x10, valid=AccessSize(4, 4),
                      impl=AccessSize(4, 4))


class Ticker(Peripheral):
    """Arms its timer at reset (if armed_on_reset) and re-arms it on
    every expiry until FIRES; toggles IRQ 0 on each; raises once."""

    REGIONS = (region('ticker'),)
    IRQ_OUTPUTS = 1

    def __init__(self):
        self.arm_on_reset = True
        self.fires = []
        self.depth = []
        self.resets = 0
        self.deadline_seen = []

    def reset(self, kind):
        self.resets += 1
        self.handle.set_irq(0, False)
        if self.arm_on_reset:
            self.handle.timer_mod_ns(self.handle.vtime_ns + PERIOD)

    def read(self, region, offset, size, attrs):
        return len(self.fires)

    def timer_expired(self):
        h = self.handle
        self.deadline_seen.append(h.timer_deadline_ns)
        self.fires.append(h.vtime_ns)
        self.depth.append(m._ext_module._in_peripheral_callback())
        h.set_irq(0, len(self.fires) % 2 == 1)
        if len(self.fires) < FIRES:
            h.timer_mod_ns(h.vtime_ns + PERIOD)
        if len(self.fires) == 2:
            raise RuntimeError('raised on purpose')


class Doomed(Peripheral):
    """Arms its timer on a write (committed when the write returns)."""

    REGIONS = (region('doomed'),)

    def __init__(self):
        self.fired = 0

    def reset(self, kind):
        pass

    def write(self, region, offset, value, size, attrs):
        self.handle.timer_mod_ns(PERIOD // 2)

    def timer_expired(self):
        self.fired += 1


class Plain(Peripheral):
    """Never arms its timer."""

    REGIONS = (region('plain'),)

    def reset(self, kind):
        pass

    def read(self, region, offset, size, attrs):
        return 0


class Sink(Peripheral):
    """GPIO input 0: the edges and their virtual time."""

    REGIONS = (region('sink'),)
    GPIO_INPUTS = 1

    def __init__(self):
        self.edges = []

    def reset(self, kind):
        pass

    def gpio_input(self, line, level):
        self.edges.append([bool(level), self.handle.vtime_ns])


class Early(Peripheral):
    """U392: arms its timer at deadline `at` in realize() (if set); at
    each reset records the deadline it sees, then does `action` there:
    None (keeps it), 'cancel', or an int (moves it there)."""

    REGIONS = (region('early'),)

    def __init__(self, at=None, action=None):
        self.at = at
        self.action = action
        self.seen = []
        self.fires = []

    def realize(self):
        if self.at is not None:
            self.handle.timer_mod_ns(self.at)

    def reset(self, kind):
        self.seen.append(self.handle.timer_deadline_ns)
        if self.action == 'cancel':
            self.handle.timer_cancel()
        elif self.action is not None:
            self.handle.timer_mod_ns(self.action)

    def write(self, region, offset, value, size, attrs):
        pass

    def timer_expired(self):
        self.fires.append([self.handle.vtime_ns,
                           self.handle.timer_deadline_ns])


FAR = 10 ** 15
early = {
    'realize': Early(PERIOD),               # survives, fires
    'build': Early(),                       # armed in build, fires
    'cancel': Early(PERIOD, 'cancel'),      # reset() cancels it
    'move': Early(PERIOD, 4 * PERIOD),      # reset() moves it
    'committed': Early(2 * PERIOD),         # armed by a write in build
    'prereset': Early(PERIOD),              # a build Device.reset
    'far': Early(FAR),                      # armed at the close
    'later': Early(FAR),                    # a later reset cancels it
}
ticker, doomed, plain, sink = Ticker(), Doomed(), Plain(), Sink()
devs = {}


def build(m):
    m.add_cpu(CPU_TYPE)
    m.add_ram('sram', 0, 0x1_0000)
    m.memory.write(0, WFI)
    devs['ticker'] = m.add_peripheral(ticker, base=0x4000_0000)
    devs['plain'] = m.add_peripheral(plain, base=0x4000_1000)
    devs['sink'] = m.add_peripheral(sink, base=0x4000_2000)
    devs['ticker'].irq_out[0].connect(devs['sink'].gpio_in(0))
    d = m.add_peripheral(doomed, base=0x4000_3000)
    m.memory.write(0x4000_3000, bytes(4))     # commits the arm
    out['doomed_armed'] = m._ext._peripheral_timer_info(d.handle)
    d.destroy()
    out['doomed_handle'] = doomed.handle is None
    for i, (key, e) in enumerate(early.items()):
        devs[key] = m.add_peripheral(e, base=0x4001_0000 + i * 0x1000)
    # outside a callback: committed after the next callback
    early['build'].handle.timer_mod_ns(3 * PERIOD)
    # the write's commit arms the timer realize() requested
    m.memory.write(0x4001_0000 + 4 * 0x1000, bytes(4))
    out['committed_armed'] = m._ext._peripheral_timer_info(
        devs['committed'].handle)
    # a reset before the machine-ready one cancels as before
    devs['prereset'].reset()


opts = {'icount': 'shift=0,sleep=off'} if icount else {}
m = Machine.local(target, build, **opts)
ext = m._ext
info = lambda name: list(ext._peripheral_timer_info(devs[name].handle))
# the machine-ready reset armed the ticker; the plain one has nothing
out['ready'] = [info('ticker'), ticker.handle.timer_deadline_ns,
                info('plain')]
# U392: what survived the machine-ready reset; a later reset cancels
out['early_ready'] = {k: info(k) for k in early}
devs['later'].reset()
out['later_reset'] = [info('later'), early['later'].handle.timer_deadline_ns]
# a reset cancels before reset(), which may arm again (or not)
ticker.arm_on_reset = False
devs['ticker'].reset()
out['reset_off'] = [info('ticker'), ticker.handle.timer_deadline_ns]
ticker.arm_on_reset = True
devs['ticker'].reset()
out['reset_on'] = [info('ticker'), ticker.handle.timer_deadline_ns]
out['resets'] = ticker.resets
start = ticker.handle.timer_deadline_ns - PERIOD


def stop():
    deadline = time.monotonic() + 60
    while ((len(ticker.fires) < FIRES or not early['move'].fires) and
           time.monotonic() < deadline):
        time.sleep(0.01)
    os.kill(os.getpid(), signal.SIGTERM)


threading.Thread(target=stop, daemon=True).start()
out['status'] = m.run()
out['fires'] = ticker.fires
out['start'] = start
out['deadline_seen'] = ticker.deadline_seen
out['depth'] = ticker.depth
out['after'] = [info('ticker'), ticker.handle.timer_deadline_ns,
                info('plain'), ext._peripheral_irq_level(
                    devs['ticker'].handle, 0)]
out['errors'] = [devs['ticker']._binding.errors,
                 devs['ticker']._binding.last_error]
out['edges'] = sink.edges
out['doomed_fired'] = doomed.fired
out['early_after'] = {k: info(k) for k in early}
out['early_seen'] = {k: e.seen for k, e in early.items()}
out['early_fires'] = {k: e.fires for k, e in early.items()}
out['early_errors'] = [devs[k]._binding.errors for k in early]
m.close()
out['closed'] = ticker.handle is None
out['early_closed'] = [e.handle is None for e in early.values()]
print(json.dumps(out))
'''


def run_child(mode, timeout=240):
    env = dict(os.environ)
    env['PYTHONPATH'] = os.pathsep.join([PKGDIR, SRCROOT, TESTS])
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    proc = subprocess.run([sys.executable, '-c', CHILD, _target(), mode],
                          env=env, cwd=PKGDIR, check=False, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=timeout)
    assert proc.returncode == 0, (
        f'child exited with {proc.returncode}:\n{proc.stderr}')
    assert not any(r in proc.stderr for r in SANITIZER_REPORTS), proc.stderr
    out = json.loads(proc.stdout.splitlines()[-1])
    out['_stderr'] = proc.stderr
    return out


def check_machine(out):
    period, fires = 2_000_000, 6
    # the destroyed peripheral was armed, then retired: never fired
    deadline, fired, dropped = out['doomed_armed']
    assert deadline == period // 2 and fired == 0 and dropped == 0, out
    assert out['doomed_handle'] is True and out['doomed_fired'] == 0, out
    ready, armed, plain = out['ready']
    assert ready[0] is not None and ready[0] == armed and ready[1:] == [0, 0]
    assert plain == [None, 0, 0], out
    assert out['reset_off'] == [[None, 0, 0], None], out
    on, armed = out['reset_on']
    assert on[0] is not None and on[0] == armed, out
    assert out['resets'] == 3, out
    # expiries at or after each deadline, re-armed from each, in order,
    # without a guest access; the deadline was cleared before the call
    times = out['fires']
    assert len(times) == fires, out
    expect = out['start'] + period
    for t in times:
        assert t >= expect, (t, expect, out)
        expect = t + period
    assert out['deadline_seen'] == [None] * fires, out
    assert out['depth'] == [1] * fires, out
    # the last expiry did not re-arm; nothing dropped
    assert out['after'][0] == [None, fires, 0], out
    assert out['after'][1] is None and out['after'][2] == [None, 0, 0], out
    # the IRQ levels the expiries set were committed: the sink saw each
    # toggle, inside the commit after its expiry (the same virtual time
    # under icount; TCG's clock moves on a little meanwhile)
    assert out['after'][3] is False, out
    edges = out['edges']
    assert [e[0] for e in edges] == [i % 2 == 0 for i in range(fires)], out
    for (_, at), t in zip(edges, times):
        assert t <= at < t + period, (at, t, out)
    # the raising expiry was recorded, and the timer went on
    assert out['errors'][0] == 1, out
    assert 'raised on purpose' in out['errors'][1], out
    assert 'Ticker.timer_expired() raised RuntimeError' in out['_stderr']
    assert out['status'] == 0 and out['closed'] is True, out
    check_ready_survival(out, period)


def check_ready_survival(out, period):
    """U392: the machine-ready reset keeps a pre-ready timer request."""
    far = 10 ** 15
    assert out['committed_armed'] == [2 * period, 0, 0], out
    assert out['early_ready'] == {
        'realize': [period, 0, 0], 'build': [3 * period, 0, 0],
        'cancel': [None, 0, 0], 'move': [4 * period, 0, 0],
        'committed': [2 * period, 0, 0], 'prereset': [None, 0, 0],
        'far': [far, 0, 0], 'later': [far, 0, 0]}, out
    assert out['later_reset'] == [[None, 0, 0], None], out
    # reset() saw the surviving request (not a cleared one), except
    # after a cancelling reset
    assert out['early_seen'] == {
        'realize': [period], 'build': [3 * period], 'cancel': [period],
        'move': [period], 'committed': [2 * period],
        'prereset': [None, None], 'far': [far], 'later': [far, None]}, out
    # each survivor fired once, at or after its deadline, deadline
    # cleared before the call; the cancelled ones never fired
    due = {'realize': period, 'build': 3 * period, 'move': 4 * period,
           'committed': 2 * period}
    fires = out['early_fires']
    # 'far' is still armed at the close, unless icount's idle warp
    # (sleep=off, nothing else armed) reached its deadline first
    if fires['far']:
        assert fires['far'] == [[far, None]], out
        assert out['early_after']['far'] == [None, 1, 0], out
    else:
        assert out['early_after']['far'] == [far, 0, 0], out
    for key in fires:
        if key == 'far':
            continue
        if key in due:
            assert len(fires[key]) == 1, (key, out)
            assert fires[key][0][0] >= due[key], (key, out)
            assert fires[key][0][1] is None, (key, out)
            assert out['early_after'][key] == [None, 1, 0], (key, out)
        else:
            assert fires[key] == [], (key, out)
    assert out['early_after']['later'] == [None, 0, 0], out
    assert out['early_after']['cancel'] == [None, 0, 0], out
    assert out['early_after']['prereset'] == [None, 0, 0], out
    assert out['early_errors'] == [0] * len(fires), out
    # the close retired every one, the armed 'far' too
    assert out['early_closed'] == [True] * len(fires), out


def test_timer_local():
    """The timer of a local machine, TCG's default clock."""
    check_machine(run_child('default'))


test_timer_local.machine = True


def test_timer_local_icount():
    """The same under icount (sleep=off): virtual time warps."""
    check_machine(run_child('icount'))


test_timer_local_icount.machine = True


def main():
    global PKGDIR, MODULE  # pylint: disable=global-statement
    parser = argparse.ArgumentParser()
    parser.add_argument('--pkgdir', default=PKGDIR)
    parser.add_argument('--module', default=MODULE)
    parser.add_argument('-k', dest='only', default=None)
    args = parser.parse_args()
    PKGDIR, MODULE = args.pkgdir, args.module
    failed = ran = skipped = 0
    for name, fn in sorted(globals().items()):
        if not name.startswith('test_') or not callable(fn):
            continue
        if args.only is not None and args.only not in name:
            continue
        reason = _skip_reason() if getattr(fn, 'machine', False) else None
        if reason:
            skipped += 1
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
        sys.stdout.flush()
    if failed:
        return 1
    return 0 if ran else 77


if __name__ == '__main__':
    sys.exit(main())
