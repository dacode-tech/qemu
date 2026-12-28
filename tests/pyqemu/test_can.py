#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# The pyqemu CAN API (U425; D77 O12):
#
# - pure Python: the IR shapes (pyqemu.ir CanBusNode, CanHostSpec and
#   LinkRef(can_bus=...)), their validation (pyqemu.construct), the
#   can_buses override section and pyqemu.overrides.can_overrides (the
#   spawn option can={'fdcan1': 'vcan0'});
# - a machine in a fresh child process: Machine.add_can_bus and
#   Machine.add_can_host (argument and host checks, one bridge per host
#   interface on any bus, no poison for a refused argument, /objects
#   paths, a host QEMU refuses leaving nothing in QOM), two
#   stm32mp1-fdcan controllers on one can-bus exchanging a frame both
#   ways, a third controller alone completing with a virtual
#   acknowledge, and the teardown under the sanitizers of an ASan/UBSan
#   build; with a host vcan0 (never created here: no sudo), a frame
#   from a controller read from a host AF_CAN socket, else that case is
#   skipped.
#
# Run, with the build tree's pyvenv (on an ASan/UBSan build, with the
# environment of tests/pyqemu/meson.build):
#
#   <build>/pyvenv/bin/python3 tests/pyqemu/test_can.py \
#       --pkgdir <build>/pyqemu [--module qemu._qemu_arm]
#
# Without --pkgdir (or PYQEMU_PKGDIR) the machine scenarios are skipped.

import argparse
import json
import os
import socket
import subprocess
import sys
import traceback

PKGDIR = os.environ.get('PYQEMU_PKGDIR')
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
from pyqemu.construct import prepare, validate_machine  # noqa: E402
from pyqemu.ir import (  # noqa: E402
    CanBusNode, CanHostSpec, DeviceNode, LinkRef, MachineIR, Override,
    OverrideError, Provenance, SchemaError,
    UnknownReferenceError, valid_can_ifname,
)
from pyqemu.overrides import apply_overrides, can_overrides  # noqa: E402

SANITIZER_REPORTS = ('ERROR: AddressSanitizer', 'ERROR: LeakSanitizer',
                     'runtime error:')
PROV = Provenance('ir', 'test', 'test_can.py')
VCAN = 'vcan0'


def raises(exc, fn, *a, **kw):
    try:
        fn(*a, **kw)
    except exc as e:
        return e
    raise AssertionError(f'{fn.__name__}{a} did not raise {exc.__name__}')


def host_has(ifname):
    try:
        socket.if_nametoindex(ifname)
    except OSError:
        return False
    return True


# The IR (pure Python)

def mini(**kw):
    """A one-CPU machine with a qom CAN controller ``c0``."""
    cpu = DeviceNode('cpu0', role='cpu', impl='qom',
                     qom_type='cortex-a15-arm-cpu')
    links = kw.pop('links', {'canbus': LinkRef(can_bus='can0')})
    dev = DeviceNode('c0', impl='qom', qom_type='stm32mp1-fdcan',
                     links=links)
    return MachineIR('m', 'arm', devices=(cpu, dev), **kw)


def test_ir_types():
    """CanBusNode/CanHostSpec are frozen; LinkRef takes can_bus."""
    h = CanHostSpec()
    assert (h.ifname, h.kind, h.ensure_fd, h.error_frames) == \
        ('vcan0', 'socketcan', False, False), h
    b = CanBusNode('can0', CanHostSpec('vcan1', ensure_fd=True))
    raises(Exception, setattr, b, 'id', 'x')
    assert hash(b) == hash(CanBusNode('can0', CanHostSpec('vcan1',
                                                          ensure_fd=True)))
    assert LinkRef(can_bus='can0').can_bus == 'can0'
    assert MachineIR('m', 'arm').can_buses == ()
    assert MachineIR('m', 'arm', can_buses=[b]).can_buses == (b,)
    for good in ('vcan0', 'can-1', 'a' * 15, 'x.y'):
        assert valid_can_ifname(good), good
    for bad in ('', 'a' * 16, '.', '..', 'a/b', 'a:b', 'a b', 'a\0', 3,
                None):
        assert not valid_can_ifname(bad), bad


def test_validate():
    """The validation pass: CAN bus shapes and can_bus link targets."""
    ok = mini(can_buses=(CanBusNode('can0'),))
    validate_machine(ok)
    validate_machine(mini(can_buses=(
        CanBusNode('can0', CanHostSpec('vcan0', error_frames=True)),)))
    e = raises(UnknownReferenceError, validate_machine, mini())
    assert 'CAN bus' in str(e), e
    for bad in (CanBusNode('0can'), CanBusNode('can#0'),
                CanBusNode('can0', CanHostSpec('a/b')),
                CanBusNode('can0', CanHostSpec(kind='xl')),
                CanBusNode('can0', CanHostSpec(ensure_fd=1)),
                CanBusNode('can0', 'vcan0')):
        raises(SchemaError, validate_machine, mini(can_buses=(bad,)))
    # one bridge per host interface
    raises(SchemaError, validate_machine, mini(can_buses=(
        CanBusNode('can0', CanHostSpec('vcan0')),
        CanBusNode('can1', CanHostSpec('vcan0')))))
    # duplicate ids
    raises(Exception, validate_machine, mini(can_buses=(
        CanBusNode('can0'), CanBusNode('can0'))))
    # a LinkRef names exactly one target
    raises(SchemaError, validate_machine, mini(
        can_buses=(CanBusNode('can0'),),
        links={'canbus': LinkRef(can_bus='can0', device='cpu0')}))
    plan = prepare(ok)
    assert plan.machine.can_buses == (CanBusNode('can0'),)


def test_override_section():
    """can_buses.<id> add/merge/replace/delete and link references."""
    m = mini(can_buses=(CanBusNode('can0'),))
    host = CanHostSpec('vcan3')
    r = apply_overrides(m, (
        Override('can_buses.can1', 'add', CanBusNode('can1'), 'r', PROV),
        Override('can_buses.can0', 'merge', {'host': host}, 'r', PROV),
        Override('c0', 'merge', {'links': {
            'canbus': LinkRef(can_bus='can1')}}, 'r', PROV)))
    buses = {b.id: b for b in r.machine.can_buses}
    assert buses['can0'].host == host and buses['can1'].host is None
    assert [e.kind for e in r.report.entries] == ['can_bus', 'can_bus',
                                                  'device'], r.report
    validate_machine(r.machine)
    # a link to a bus that a delete removed
    raises(UnknownReferenceError, apply_overrides, m, (
        Override('can_buses.can0', 'delete', None, 'r', PROV),
        Override('c0', 'merge', {'links': {
            'canbus': LinkRef(can_bus='can0')}}, 'r', PROV)))
    raises(OverrideError, apply_overrides, m, (
        Override('can_buses.can0', 'merge', {'id': 'x'}, 'r', PROV),))
    raises(SchemaError, apply_overrides, m, (
        Override('can_buses.can0', 'merge', {'host': CanHostSpec('a b')},
                 'r', PROV),))
    raises(OverrideError, apply_overrides, m, (
        Override('can_buses.can0', 'add', CanBusNode('can0'), 'r', PROV),))
    r = apply_overrides(m, (Override('can_buses.can0', 'replace',
                                     CanBusNode('can0', host), 'r', PROV),))
    assert r.machine.can_buses[0].host == host


def test_can_overrides():
    """The spawn option can={...}: every value form and its errors."""
    m = mini(links={}, can_buses=(CanBusNode('ext', CanHostSpec('vcan7')),))
    assert can_overrides(m, None) == ()
    out = can_overrides(m, {'c0': 'vcan0'})
    assert [o.target for o in out] == ['can_buses.can-vcan0', 'c0'], out
    assert out[0].value == CanBusNode('can-vcan0', CanHostSpec('vcan0'))
    plan = prepare(m, extra=out)
    dev = {d.id: d for d in plan.machine.devices}['c0']
    assert dev.links['canbus'] == LinkRef(can_bus='can-vcan0')
    # a bus mapping, internal; the declared bus as it is
    out = can_overrides(m, {'c0': {'bus': 'can0'}})
    assert out[0].value == CanBusNode('can0'), out
    out = can_overrides(m, {'c0': {'bus': 'ext'}})
    assert [o.target for o in out] == ['c0'], out
    out = can_overrides(m, {'c0': {'bus': 'ext', 'ifname': 'vcan7'}})
    assert len(out) == 1, out
    out = can_overrides(m, {'c0': {'bus': 'b', 'ifname': 'vcan1',
                                   'ensure_fd': True}})
    assert out[0].value.host == CanHostSpec('vcan1', ensure_fd=True), out
    out = can_overrides(m, {'c0': CanBusNode('b2')})
    assert out[0].value == CanBusNode('b2'), out
    # None: unconnected (only a declared link is removed)
    assert can_overrides(m, {'c0': None}) == ()
    linked = mini(can_buses=(CanBusNode('can0'),))
    out = can_overrides(linked, {'c0': None})
    plan = prepare(linked, extra=out)
    assert 'canbus' not in {d.id: d for d in plan.machine.devices}[
        'c0'].links
    for bad in ({'nope': 'vcan0'}, {'c0': 'a/b'}, {'c0': 3},
                {'c0': {'ifname': 'vcan0'}}, {'c0': {'bus': 'b', 'x': 1}},
                {'c0': {'bus': 'b', 'ensure_fd': True}},
                {'c0': {'bus': 'ext', 'ifname': 'vcan8'}},
                {'c0': {'bus': '0bad'}}, ['c0']):
        raises(OverrideError, can_overrides, m, bad)
    # two controllers, one bus id with two different hosts
    two = MachineIR('m', 'arm', devices=mini().devices + (
        DeviceNode('c1', impl='qom', qom_type='stm32mp1-fdcan'),))
    raises(OverrideError, can_overrides, two, {
        'c0': {'bus': 'b', 'ifname': 'vcan0'}, 'c1': {'bus': 'b'}})
    out = can_overrides(two, {'c0': 'vcan0', 'c1': 'vcan0'})
    assert [o.target for o in out] == ['can_buses.can-vcan0', 'c0', 'c1']
    raises(TypeError, can_overrides, {}, {})


# The machine (child processes)

MCAN = r'''
CREL, ENDN, TEST, CCCR = 0x00, 0x04, 0x10, 0x18
IR, IE, ILS, ILE = 0x50, 0x54, 0x58, 0x5c
SIDFC, XIDFC, RXF0C, RXF0S, RXF1C, RXBC = 0x84, 0x88, 0xa0, 0xa4, 0xb0, 0xac
TXBC, TXBRP, TXBAR, TXBTO, TXBTIE, TXEFC = 0xc0, 0xcc, 0xd0, 0xd8, 0xe0, 0xf0
IR_TC = 1 << 9


def std(i):
    return i << 18


class MCan:
    """An M_CAN at base with its message RAM at mram, through mem."""

    def __init__(self, mem, base, mram, attrs=None):
        self.mem, self.base, self.mram, self.attrs = mem, base, mram, attrs

    def rd(self, reg):
        return int.from_bytes(self.mem.read(self.base + reg, 4,
                                            attrs=self.attrs), 'little')

    def wr(self, reg, val):
        self.mem.write(self.base + reg, val.to_bytes(4, 'little'),
                       attrs=self.attrs)

    def mrd(self, off):
        return int.from_bytes(self.mem.read(self.mram + off, 4,
                                            attrs=self.attrs), 'little')

    def mwr(self, off, val):
        self.mem.write(self.mram + off, val.to_bytes(4, 'little'),
                       attrs=self.attrs)

    def setup(self, sa):
        """The Linux m_can layout of one controller at element offset sa."""
        cccr = self.rd(CCCR)
        self.wr(CCCR, cccr | 1)
        self.wr(CCCR, cccr | 3)
        self.wr(SIDFC, sa)
        self.wr(XIDFC, sa + 0x100)
        self.wr(RXF0C, (sa + 0x200) | 8 << 16)
        self.wr(RXF1C, (sa + 0x400) | 8 << 16)
        self.wr(RXBC, sa + 0x600)
        self.wr(TXEFC, (sa + 0x800) | 8 << 16)
        self.wr(TXBC, (sa + 0x900) | 4 << 16 | 4 << 24)
        self.wr(CCCR, self.rd(CCCR) & ~3)
        self.wr(IR, 0xffffffff)
        self.sa = sa

    def tx(self, t0, d0):
        a = self.sa + 0x900
        for i, v in enumerate((t0, 4 << 16, d0, 0)):
            self.mwr(a + 4 * i, v)
        self.wr(TXBTIE, 1)
        self.wr(TXBAR, 1)
        return [self.rd(TXBRP), self.rd(TXBTO), self.rd(IR) & IR_TC]

    def rx(self):
        """(fill level of Rx FIFO 0, its first element T0, data word)."""
        a = self.sa + 0x200
        return [self.rd(RXF0S) & 0x7f, self.mrd(a), self.mrd(a + 8)]
'''

CHILD_API = r'''
import json, socket, struct, sys
from pyqemu.board import *
VCAN = sys.argv[1] or None
out = {}
MRAM = 0x4401_1000
BASES = (0x4400_E000, 0x4400_F000, 0x4401_0000)


def err(fn, *a, **kw):
    try:
        fn(*a, **kw)
    except Exception as e:  # pylint: disable=broad-except
        return type(e).__name__
    return 'none'


def build(m):
    m.add_cpu('cortex-a15-arm-cpu')
    ram = m.add_ram('mram', MRAM, 0x2800)
    k = m.clock('fdcan_k', 10_000_000)
    bus = m.add_can_bus('can0')
    lone = m.add_can_bus('can1')
    out['bus'] = [bus.name, bus.path, repr(bus), lone.path]
    out['bus_err'] = [err(m.add_can_bus, 'can0'), err(m.add_can_bus, '0x'),
                      err(m.add_can_bus, 'a/b'), err(m.add_can_bus, 7)]
    out['host_err'] = [
        err(m.add_can_host, 'can0'), err(m.add_can_host, bus, 'xl'),
        err(m.add_can_host, bus, ifname='a/b'),
        err(m.add_can_host, bus, ifname='x' * 16),
        err(m.add_can_host, bus, ifname=3),
        err(m.add_can_host, bus, ensure_fd=1),
        err(m.add_can_host, bus, error_frames='no'),
        err(m.add_can_host, bus, ifname='pyqemucan9'),
        err(m.add_can_host, bus, name='0bad')]
    for i, (base, tt, b) in enumerate(((BASES[0], True, bus),
                                       (BASES[1], False, bus),
                                       (BASES[2], False, lone))):
        d = Device('stm32mp1-fdcan', mram=ram, canbus=b, ttcan=tt,
                   **{'mram-offset': 0})
        d.clock_in('kclk').connect(k)
        m.attach(d, name=f'fdcan{i + 1}')
        d.mmio[0].map(base)
        out.setdefault('links', []).append(
            [d.props['canbus'], d.props['mram'], d.props['ttcan']])
    # a CanBus on a property that is no link (checked before QEMU) and
    # on a link of another type (QEMU refuses it)
    out['wrong_link'] = [err(Device, 'pl011', chardev=bus),
                         err(Device, 'stm32mp1-fdcan', mram=bus)]
    # one bridge per host interface and machine, on any bus: a stand-in
    # host on can0 (a wrapper with no QOM object, registered as
    # add_can_host does) makes a second bridge of its interface on can1
    # refused before QEMU, so the construction is not poisoned (without
    # the check, QEMU would refuse lo, no CAN interface, and poison it)
    fake = CanHost(m, None, 'fake', bus, 'socketcan', 'lo')
    m._can['fake'] = fake
    out['cross_dup'] = [err(m.add_can_host, lone, ifname='lo'),
                        err(m.add_can_host, bus, ifname='lo')]
    del m._can['fake']
    if VCAN:
        host = m.add_can_host(bus, ifname=VCAN)
        out['host'] = [host.path, host.ifname, host.bus.name, host.kind]
        out['host_dup'] = [err(m.add_can_host, bus, ifname=VCAN),
                           err(m.add_can_host, lone, ifname=VCAN)]


with Machine.local('arm', build) as m:
    out['phase'] = m.phase
    out['outside'] = err(m.add_can_bus, 'late')
    c1 = MCan(m.memory, BASES[0], MRAM)
    c2 = MCan(m.memory, BASES[1], MRAM)
    c3 = MCan(m.memory, BASES[2], MRAM)
    out['crel'] = [c.rd(CREL) for c in (c1, c2, c3)]
    c1.setup(0)
    c2.setup(0x1400)
    c3.setup(0)
    if VCAN:
        s = socket.socket(socket.AF_CAN, socket.SOCK_RAW, socket.CAN_RAW)
        s.bind((VCAN,))
        s.settimeout(5)
    out['tx12'] = c1.tx(std(0x123), 0xdeadbeef)
    out['rx2'] = c2.rx()
    out['rx1'] = c1.rx()
    out['tx21'] = c2.tx(std(0x124), 0x55)
    out['rx1b'] = c1.rx()
    # FDCAN3 alone on can1: a virtual acknowledge (O4), no frame out
    out['tx3'] = c3.tx(std(0x125), 0x1)
    out['rx2b'] = c2.rx()
    if VCAN:
        fr = s.recv(72)
        cid, dlc, data = struct.unpack('=IB3x8s', fr[:16])
        out['vcan'] = [cid, dlc, data[:4].hex()]
        s.close()
    m.reset()
    out['reset'] = [c1.rd(CCCR), c2.rd(CCCR)]
print(json.dumps(out))
'''

CHILD_REFUSED = r'''
import json, sys
from pyqemu.board import *
out = {}


def build(m):
    m.add_cpu('cortex-a15-arm-cpu')
    bus = m.add_can_bus('can0')
    try:
        m.add_can_host(bus, ifname=sys.argv[1])
    except Exception as e:  # pylint: disable=broad-except
        out['err'] = [type(e).__name__, str(e)]
    out['left'] = sorted(m._can)
    out['bus'] = bus.path
    # the refused host left nothing in QOM: its /objects id is free
    # (QEMU's object_property_try_add_child() would refuse a taken one)
    out['reuse'] = m.add_can_bus('can0-host0').path


try:
    Machine.local('arm', build)
    out['result'] = 'built'
except Exception as e:  # pylint: disable=broad-except
    out['result'] = type(e).__name__
print(json.dumps(out))
'''


def test_can_host_refused():
    """U425: QEMU refuses the host (lo is no CAN interface): D26."""
    out = run_child(CHILD_REFUSED, 'lo')
    # the extension's QEMUError from complete(); the object is
    # unparented and released, the construction is poisoned (D26)
    assert out['err'][0] == 'QEMUError', out
    assert out['left'] == ['can0'] and out['bus'] == '/objects/can0', out
    assert out['reuse'] == '/objects/can0-host0', out
    assert out['result'] == 'ConstructionError', out


test_can_host_refused.machine = True
test_can_host_refused.lo = True


def _skip_machine():
    if not PKGDIR:
        return 'PYQEMU_PKGDIR (the <build>/pyqemu directory) is not set'
    if MODULE.split('_qemu_', 1)[-1] != 'arm':
        return 'the scenario uses the arm target'
    return None


def run_child(script, *args, timeout=300):
    env = dict(os.environ)
    env['PYTHONPATH'] = os.pathsep.join([PKGDIR, SRCROOT, TESTS])
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    proc = subprocess.run([sys.executable, '-c', MCAN + script, *args],
                          env=env, cwd=PKGDIR, check=False, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=timeout)
    assert proc.returncode == 0, (
        f'child exited with {proc.returncode}:\n{proc.stderr}')
    assert not any(r in proc.stderr for r in SANITIZER_REPORTS), (
        f'a sanitizer reported an error:\n{proc.stderr}')
    return json.loads(proc.stdout.splitlines()[-1])


CREL_RESET = 0x32141218
TX_DONE = [0, 1, 1 << 9]        # TXBRP 0, TXBTO bit 0, IR.TC


def check_api(out, vcan):
    assert out['bus'] == ['can0', '/objects/can0', '<CanBus can0>',
                          '/objects/can1'], out
    assert out['bus_err'] == ['ValueError', 'ValueError', 'ValueError',
                              'TypeError'], out
    # a refused argument changes nothing and does not poison the
    # construction (the machine below is ready); no host pyqemucan9
    # (on a host that is not Linux, the socketcan check comes first)
    missing = 'ValueError' if sys.platform.startswith('linux') \
        else 'RuntimeError'
    assert out['host_err'] == ['TypeError', 'ValueError', 'ValueError',
                               'ValueError', 'TypeError', 'TypeError',
                               'TypeError', missing, 'ValueError'], out
    # the RAM region's canonical path is /machine/mram[0] (its owner's
    # child)
    assert [[b, r.startswith('/machine/mram'), t]
            for b, r, t in out['links']] == [
        ['/objects/can0', True, True], ['/objects/can0', True, False],
        ['/objects/can1', True, False]], out
    assert out['wrong_link'] == ['TypeError', 'QEMUError'], out
    assert out['cross_dup'] == ['ValueError', 'ValueError'], out
    assert out['phase'] == 'ready' and out['outside'] == 'RuntimeError', out
    assert out['crel'] == [CREL_RESET] * 3, out
    # FDCAN1 -> FDCAN2 over can0, not back to the sender
    assert out['tx12'] == TX_DONE, out
    assert out['rx2'] == [1, 0x123 << 18, 0xdeadbeef], out
    assert out['rx1'][0] == 0, out
    assert out['tx21'] == TX_DONE, out
    assert out['rx1b'] == [1, 0x124 << 18, 0x55], out
    # FDCAN3 alone on can1: virtual acknowledge, nothing reaches can0
    assert out['tx3'] == TX_DONE, out
    assert out['rx2b'][0] == 1, out
    assert out['reset'] == [1, 1], out
    if vcan:
        assert out['host'] == ['/objects/can0-host0', VCAN, 'can0',
                               'socketcan'], out
        assert out['host_dup'] == ['ValueError', 'ValueError'], out
        assert out['vcan'] == [0x123, 4, 'efbeadde'], out


def test_can_api():
    """U425: add_can_bus/add_can_host, two controllers on one bus."""
    check_api(run_child(CHILD_API, ''), '')


test_can_api.machine = True


def test_can_host_vcan():
    """U425: a frame from a controller on the host vcan0 (if present)."""
    check_api(run_child(CHILD_API, VCAN), VCAN)


test_can_host_vcan.machine = True
test_can_host_vcan.vcan = True


def main():
    global PKGDIR, MODULE  # pylint: disable=global-statement
    parser = argparse.ArgumentParser()
    parser.add_argument('--pkgdir', default=PKGDIR)
    parser.add_argument('--module', default=MODULE)
    parser.add_argument('-k', dest='only', default=None)
    args = parser.parse_args()
    PKGDIR, MODULE = args.pkgdir, args.module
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
        if reason is None and getattr(fn, 'lo', False) and \
                (not sys.platform.startswith('linux') or
                 not host_has('lo')):
            reason = 'needs a Linux host with an lo interface'
        if reason is None and getattr(fn, 'vcan', False) and \
                not host_has(VCAN):
            reason = f'the host has no {VCAN} interface (never created here)'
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
