#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# The qdev clocks of Python peripherals (U393): the pure-Python
# PeripheralHandle clock API (set_clock, clock_hz) and declaration
# checks (CLOCK_INPUTS/CLOCK_OUTPUTS), and, with a build tree, a local
# machine where
#
# - a source peripheral's clock output drives a sink peripheral's clock
#   input: a guest-visible write to the source requests a frequency,
#   the commit after the write propagates it, and the sink's
#   clock_changed() runs as a callback inside that propagation (callback
#   depth, handle.clock_hz already the new value, vtime set), and the
#   timer it arms from there is committed;
# - an unchanged request propagates nothing; 0 Hz is a stopped clock;
# - a machine clock (Machine.clock) drives another input: the value is
#   seen before realize() and reset() (refreshed) and a change of the
#   machine clock reaches clock_changed();
# - an unconnected input reads 0; Device.clock_out/clock_in are the
#   qdev clocks (hz readable from outside);
# - a raising clock_changed() is recorded, the propagation goes on;
# - a request before realize is committed after the machine-ready
#   reset; a reset does not reset a clock (the model re-requests);
# - add_peripheral refuses an unknown clocks= input, a non-Clock, a
#   clock name that is a region's, and the close retires everything
#   (ASan/UBSan: no use after release).
#
# Run (on an ASan/UBSan build, preload the runtime as
# tests/pyqemu/meson.build does):
#   <build>/pyvenv/bin/python3 tests/pyqemu/test_peripheral_clock.py \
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

def test_handle_clock_api():
    """The handle's clock lists, as the extension shares them."""
    h = pp.PeripheralHandle('c', 0, (), clock_inputs=('in',),
                            clock_outputs=('out', 'aux'))
    # pylint: disable=protected-access
    assert h.clock_inputs == ('in',) and h.clock_outputs == ('out', 'aux')
    assert h._clock_in == [0] and h._clock_out == [0, 0]
    assert h.clock_hz('in') == 0 and h.clock_hz('out') == 0
    h.set_clock('aux', 32768)
    assert h._clock_out == [0, 32768] and h.clock_hz('aux') == 32768
    h._clock_in[0] = 24_000_000            # the extension's refresh
    assert h.clock_hz('in') == 24_000_000
    h.set_clock('out', 0xffff_ffff)
    for bad in (-1, 1 << 32):
        assert raises(ValueError, h.set_clock, 'out', bad)
    for bad in (1.5, '1', True, None):
        assert raises(TypeError, h.set_clock, 'out', bad)
    assert raises(KeyError, h.set_clock, 'in', 1)       # an input
    assert raises(KeyError, h.set_clock, 'nope', 1)
    assert raises(KeyError, h.clock_hz, 'nope')
    assert raises(TypeError, h.clock_hz, 1)
    # the base class's hook does nothing; no clocks by default
    assert pp.Peripheral.clock_changed(object(), 'x', 1) is None
    assert pp.Peripheral.CLOCK_INPUTS == pp.Peripheral.CLOCK_OUTPUTS == ()


def test_clock_declarations():
    """_clocks() checks CLOCK_INPUTS/CLOCK_OUTPUTS before QEMU."""
    region = pp.MMIORegion('regs', 0x10)

    def make(ins, outs):
        cls = type('P', (pp.Peripheral,), {
            'REGIONS': (region,), 'CLOCK_INPUTS': ins,
            'CLOCK_OUTPUTS': outs, 'reset': lambda self, kind: None})
        return cls()
    # pylint: disable=protected-access
    assert pp._clocks(make(('a',), ('b', 'c')), (region,)) == \
        (('a',), ('b', 'c'))
    assert pp._clocks(make([], []), (region,)) == ((), ())
    for ins, outs in ((('a',), ('a',)), (('regs',), ()), ((), ('a', 'a')),
                      (('a b',), ()), (('',), ()), (('sysbus-irq',), ()),
                      (tuple(f'c{i}' for i in range(pp.MAX_CLOCKS + 1)),
                       ())):
        assert raises(ValueError, pp._clocks, make(ins, outs),
                      (region,)), (ins, outs)
    for ins, outs in (('a', ()), ((1,), ()), ((), None)):
        assert raises(TypeError, pp._clocks, make(ins, outs),
                      (region,)), (ins, outs)


# --- a local machine --------------------------------------------------------

CHILD = r'''
import json, sys
from pyqemu.board import *

target = sys.argv[1]
CPU_TYPE = 'cortex-a15-arm-cpu'
WFI = bytes.fromhex('03f020e3fdffffea')
out = {}


def region(name):
    return MMIORegion(name, 0x10, valid=AccessSize(4, 4),
                      impl=AccessSize(4, 4))


class Source(Peripheral):
    """A clock output; a write requests that many Hz; requests 1000 Hz
    in realize() (committed after the machine-ready reset)."""

    REGIONS = (region('src'),)
    CLOCK_OUTPUTS = ('out',)

    def __init__(self):
        self.requests = []

    def realize(self):
        self.handle.set_clock('out', 1000)

    def reset(self, kind):
        pass

    def write(self, region, offset, value, size, attrs):
        self.handle.set_clock('out', value)


class Sink(Peripheral):
    """Two clock inputs; records every change and what it sees, arms
    its timer one period of 'in' ahead on each change."""

    REGIONS = (region('sink'),)
    CLOCK_INPUTS = ('in', 'mclk')

    def __init__(self):
        self.changes = []
        self.seen = {}
        self.raise_on = None

    def realize(self):
        self.seen['realize'] = [self.handle.clock_hz('in'),
                                self.handle.clock_hz('mclk')]

    def reset(self, kind):
        self.seen.setdefault('reset', []).append(
            [self.handle.clock_hz('in'), self.handle.clock_hz('mclk')])

    def read(self, region, offset, size, attrs):
        return self.handle.clock_hz('in')

    def clock_changed(self, name, hz):
        h = self.handle
        self.changes.append([name, hz, h.clock_hz(name), h.vtime_ns,
                             EXT[0]._in_peripheral_callback()])
        if name == 'in' and hz:
            h.timer_mod_ns(h.vtime_ns + 10 ** 9 // hz)
        if self.raise_on == hz:
            raise RuntimeError('raised on purpose')


class Clash(Peripheral):
    REGIONS = (region('x'),)
    CLOCK_INPUTS = ('x',)

    def reset(self, kind):
        pass


src, sink = Source(), Sink()
devs = {}
EXT = []


def build(m):
    EXT.append(m._ext_module)
    m.add_cpu(CPU_TYPE)
    m.add_ram('sram', 0, 0x1_0000)
    m.memory.write(0, WFI)
    mclk = m.clock('mclk', 2_000_000)
    devs['src'] = m.add_peripheral(src, base=0x4000_0000)
    # refused before QEMU: unknown input, not a Clock, a name clash
    errs = []
    for bad in ({'nope': mclk}, {'in': 5}):
        try:
            m.add_peripheral(Sink(), clocks=bad)
        except (ValueError, TypeError) as e:
            errs.append(type(e).__name__)
    try:
        m.add_peripheral(Clash())
    except ValueError as e:
        errs.append(type(e).__name__)
    out['errors'] = errs
    devs['sink'] = m.add_peripheral(
        sink, base=0x4000_1000,
        clocks={'in': devs['src'].clock_out('out'), 'mclk': mclk})
    devs['loose'] = m.add_peripheral(Sink(), base=0x4000_2000)
    out['build'] = [devs['src'].clock_out('out').hz,
                    devs['sink'].clock_in('in').hz,
                    devs['sink'].clock_in('mclk').hz]
    devs['mclk'] = mclk


m = Machine.local(target, build)
s, k = devs['src'], devs['sink']
# the machine-ready reset committed realize()'s 1000 Hz request
out['ready'] = [s.clock_out('out').hz, k.clock_in('in').hz,
                sink.handle.clock_hz('in'), list(sink.changes),
                json.loads(json.dumps(sink.seen)),
                devs['loose'].clock_in('in').hz,
                devs['loose'].peripheral.handle.clock_hz('mclk')]
sink.changes.clear()
m.memory.write(0x4000_0000, (32768).to_bytes(4, 'little'))
out['write'] = [list(sink.changes), k.clock_in('in').hz,
                int.from_bytes(m.memory.read(0x4000_1000, 4), 'little'),
                m._ext._peripheral_timer_info(k.handle)[0]]
sink.changes.clear()
m.memory.write(0x4000_0000, (32768).to_bytes(4, 'little'))    # same
m.memory.write(0x4000_0000, bytes(4))                         # stopped
out['stop'] = [list(sink.changes), k.clock_in('in').hz]
sink.changes.clear()
sink.raise_on = 7
m.memory.write(0x4000_0000, (7).to_bytes(4, 'little'))
m.memory.write(0x4000_0000, (8).to_bytes(4, 'little'))
out['raise'] = [list(sink.changes), k._binding.errors,
                k._binding.last_error]
sink.changes.clear()
devs['mclk'].hz = 3_000_000
out['mclk'] = [list(sink.changes), k.clock_in('mclk').hz]
sink.seen.clear()
m.reset()
out['reset'] = [sink.seen, s.clock_out('out').hz, k.clock_in('in').hz]
m.close()
out['closed'] = [src.handle is None, sink.handle is None]
print(json.dumps(out))
'''


def run_child():
    env = dict(os.environ)
    env['PYTHONPATH'] = os.pathsep.join([PKGDIR, SRCROOT])
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    proc = subprocess.run([sys.executable, '-c', CHILD, _target()],
                          env=env, cwd=PKGDIR, check=False, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=240)
    assert proc.returncode == 0, proc.stderr
    assert not any(r in proc.stderr for r in SANITIZER_REPORTS), proc.stderr
    assert 'clock_changed() raised RuntimeError' in proc.stderr, proc.stderr
    return json.loads(proc.stdout.splitlines()[-1])


def test_clock_local():
    """Clock outputs to inputs between peripherals and machine clocks."""
    out = run_child()
    assert out['errors'] == ['ValueError', 'TypeError', 'ValueError'], out
    # in build: the request of realize() is not committed yet; the
    # machine clock reached the input at its connection
    assert out['build'] == [0, 0, 2_000_000], out
    src_hz, in_hz, handle_in, changes, seen, loose, loose_m = out['ready']
    assert (src_hz, in_hz, handle_in) == (1000, 1000, 1000), out
    # realize() and the machine-ready reset saw the refreshed inputs;
    # the 1000 Hz request propagated after it, as a callback
    assert seen == {'realize': [0, 2_000_000],
                    'reset': [[0, 2_000_000]]}, out
    assert [c[:3] for c in changes] == [['in', 1000, 1000]], out
    assert changes[0][4] is True, out
    # an unconnected input is a stopped clock
    assert (loose, loose_m) == (0, 0), out
    changes, in_hz, read, deadline = out['write']
    assert [c[:3] for c in changes] == [['in', 32768, 32768]], out
    assert all(c[4] for c in changes), out
    assert in_hz == read == 32768, out
    # the timer armed inside clock_changed() was committed
    assert deadline == changes[0][3] + 10 ** 9 // 32768, out
    # an unchanged request propagates nothing; 0 Hz is stopped
    assert [c[:3] for c in out['stop'][0]] == [['in', 0, 0]], out
    assert out['stop'][1] == 0, out
    # a raising clock_changed() is recorded; the next change goes on
    assert [c[:2] for c in out['raise'][0]] == [['in', 7], ['in', 8]], out
    assert out['raise'][1] == 1, out
    assert 'clock_changed: RuntimeError' in out['raise'][2], out
    # a machine clock change reaches the input
    assert [c[:3] for c in out['mclk'][0]] == \
        [['mclk', 3_000_000, 3_000_000]], out
    assert out['mclk'][1] == 3_000_000, out
    # a reset does not reset a clock; reset() sees the current values
    seen, src_hz, in_hz = out['reset']
    assert seen == {'reset': [[8, 3_000_000]]}, out
    assert (src_hz, in_hz) == (8, 8), out
    assert out['closed'] == [True, True], out


test_clock_local.machine = True


def main():
    global PKGDIR, MODULE  # pylint: disable=global-statement
    parser = argparse.ArgumentParser()
    parser.add_argument('--pkgdir', default=PKGDIR)
    parser.add_argument('--module', default=MODULE)
    args = parser.parse_args()
    PKGDIR, MODULE = args.pkgdir, args.module
    failed = ran = 0
    for name, fn in sorted(globals().items()):
        if not name.startswith('test_') or not callable(fn):
            continue
        reason = _skip_reason() if getattr(fn, 'machine', False) else None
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
        sys.stdout.flush()
    if failed:
        return 1
    return 0 if ran else 77


if __name__ == '__main__':
    sys.exit(main())
