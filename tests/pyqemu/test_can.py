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
# The STM32MP157C-DK2 FDCAN wiring (U425; D77 O10, O11), last in this
# file:
#
# - pure Python: the DK2 machine IR over the synthetic SVD (no FDCAN
#   blocks: no controller) and over the pinned ST SVD (FDCAN1/FDCAN2 as
#   stm32mp1-fdcan, not svd_stub: MMIO, GIC SPIs 19/21 and 20/22, the
#   whole shared message RAM at mram-offset 0 on both, TTCAN on FDCAN1
#   only, kclk, no CAN bus by default);
# - the DK2 machine over the pinned ST SVD in a fresh child: the two
#   controllers' registers behind the TT_FDCAN gate, a virtual
#   acknowledge on each, unconnected by default; their interrupt lines
#   on GIC SPIs 19/21 and 20/22 (read by a guest); with the override
#   can={'fdcan1': {'bus': 'can0'}, 'fdcan2': {'bus': 'can0'}} a frame
#   from FDCAN1 to FDCAN2 through the shared message RAM (element
#   offsets 0x0 and 0x1400 programmed as the Linux m_can driver does);
#   and the same override passed through Machine.spawn(build_args=).
#
# Run, with the build tree's pyvenv (on an ASan/UBSan build, with the
# environment of tests/pyqemu/meson.build):
#
#   <build>/pyvenv/bin/python3 tests/pyqemu/test_can.py \
#       --pkgdir <build>/pyqemu [--module qemu._qemu_arm]
#
# Without --pkgdir (or PYQEMU_PKGDIR) the machine scenarios are skipped;
# the pinned-SVD ones are skipped when the SVD is not available locally
# (PYQEMU_STM32MP157_SVD or the user input cache, D22).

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


# The STM32MP157C-DK2 FDCAN wiring (U425; D77 O10, O11): the pinned
# ST SVD (PYQEMU_STM32MP157_SVD or the user input cache, D22); its
# cases are skipped without it.

# pylint: disable=wrong-import-position,wrong-import-order
from pyqemu.catalogue import InputCache  # noqa: E402
from pyqemu.ir import ClockRef, ProvenanceError  # noqa: E402
from pyqemu.machines import stm32mp157c_dk2 as dk2  # noqa: E402
import stm32mp157_synth as synth  # noqa: E402

SVD_ENV = 'PYQEMU_STM32MP157_SVD'
_SVD = []


def svd():
    """The imported pinned SVD, or None when it is not available."""
    if not _SVD:
        try:
            _SVD.append(dk2.load_svd(InputCache.user(allow_fetch=False),
                                     local=os.environ.get(SVD_ENV) or None))
        except ProvenanceError as e:
            _SVD.append(None)
            print(f'note: no STM32MP157 SVD ({e})')
    return _SVD[0]


def _skip_svd():
    if svd() is None:
        return 'the pinned STM32MP157 SVD is not available locally'
    return None


def fdcan_nodes(plan):
    return {d.id: d for d in plan.machine.devices
            if d.id in ('fdcan1', 'fdcan2', 'ccu')}


def test_dk2_ir_synthetic():
    """No FDCAN blocks in the synthetic SVD: no controller, no fdcan_k
    (the ETH node's eth_hclk only, U492)."""
    plan = dk2.prepare_machine(synth.svd(), strict_gates=False)
    assert not fdcan_nodes(plan), fdcan_nodes(plan)
    assert [c.id for c in plan.machine.clocks] == [dk2.ETH_CLOCK]
    assert plan.machine.can_buses == ()


def test_dk2_ir():
    """U425: FDCAN1/FDCAN2 C devices on the pinned SVD (O10, O11)."""
    plan = dk2.prepare_machine(svd())
    nodes = fdcan_nodes(plan)
    assert nodes['ccu'].impl == 'svd_stub', nodes['ccu']
    for did, ttcan, gate_off, spis in (('fdcan1', True, 0x0, (19, 21)),
                                       ('fdcan2', False, 0x1000,
                                        (20, 22))):
        n = nodes[did]
        assert (n.impl, n.qom_type, n.registers) == \
            ('qom', dk2.FDCAN_TYPE, None), n
        assert dict(n.props) == {'ttcan': ttcan, 'mram-offset': 0}, n
        # O10: no canbus link by default
        assert dict(n.links) == {'mram': LinkRef(memory='fdcan_mram')}, n
        assert dict(n.clock_in) == {'kclk': ClockRef(clock='fdcan_k')}
        (x,) = n.mmio
        assert (x.region, x.base, x.size, x.container) == \
            (0, gate_off, 0x400, 'tt_fdcan-bus'), x
        assert [(o.name, o.line) for o in n.irq_out] == [('it0', 0),
                                                         ('it1', 1)]
        links = {lk.id: lk for lk in plan.machine.irq_links}
        assert [(links[f'{did}_it{i}'].target.device,
                 links[f'{did}_it{i}'].target.line) for i in (0, 1)] == \
            [('gic', s) for s in spis], links
    gate = {d.id: d for d in plan.machine.devices}['tt_fdcan-gate']
    assert (gate.mmio[0].base, gate.mmio[0].size) == (0x4400E000, 0x6000)
    mram = {n.id: n for n in plan.machine.memory}['fdcan_mram']
    assert (mram.base, mram.size, mram.container) == \
        (0x3000, 0x2800, 'tt_fdcan-bus'), mram
    # U443: the console UART's kernel clock beside it (test_console.py),
    # U492: and the ETH node's hclk
    assert [(c.id, c.kind, c.hz) for c in plan.machine.clocks] == \
        [('fdcan_k', 'source', 24_000_000),
         (dk2.UART_CLOCK, 'source', dk2.UART_CLOCK_HZ),
         (dk2.ETH_CLOCK, 'source', dk2.ETH_CLOCK_HZ)]
    assert plan.machine.can_buses == ()
    # the spawn override: both controllers on one internal bus
    plan = dk2.prepare_machine(svd(), can={'fdcan1': {'bus': 'can0'},
                                           'fdcan2': {'bus': 'can0'}})
    nodes = fdcan_nodes(plan)
    assert [b.id for b in plan.machine.can_buses] == ['can0']
    for did in ('fdcan1', 'fdcan2'):
        assert nodes[did].links['canbus'] == LinkRef(can_bus='can0')
    plan = dk2.prepare_machine(svd(), can={'fdcan1': 'vcan0'})
    assert plan.machine.can_buses[0].host == CanHostSpec('vcan0')
    assert 'canbus' not in fdcan_nodes(plan)['fdcan2'].links


test_dk2_ir.skip = _skip_svd


CHILD_DK2 = r'''
import json, sys
from pyqemu.board import Machine, Attrs
from pyqemu.construct import IRBuilder
from pyqemu.machines import stm32mp157c_dk2 as dk2
svd = dk2.load_svd(local=sys.argv[1] or None)
can = json.loads(sys.argv[2])
b = IRBuilder(dk2.prepare_machine(svd, can=can), warn=None)
S = Attrs(secure=True)
MRAM = 0x4401_1000
out = {}


with Machine.local('arm', b, **b.local_options()) as m:
    c = b.result
    devs = {i: c.devices[i] for i in ('fdcan1', 'fdcan2', 'ccu')}
    out['types'] = [d.type for d in devs.values()]
    out['props'] = [[d.props['ttcan'], d.props['mram-offset'],
                     d.props['mram'], d.props['canbus']]
                    for d in (devs['fdcan1'], devs['fdcan2'])]
    out['kclk'] = [devs['fdcan1'].clock_in('kclk').hz,
                   devs['fdcan2'].clock_in('kclk').hz]
    out['can_buses'] = sorted(c.can_buses)
    c1 = MCan(m.memory, 0x4400_E000, MRAM, S)
    c2 = MCan(m.memory, 0x4400_F000, MRAM, S)
    out['crel'] = [c1.rd(CREL), c1.rd(ENDN), c2.rd(CREL)]
    c1.setup(0)
    c2.setup(0x1400)
    if not can:
        # O10: each alone, a virtual acknowledge (O4), nothing received
        out['ack1'] = c1.tx(std(0x1), 0x1)
        out['ack2'] = c2.tx(std(0x2), 0x2)
        out['rx'] = [c1.rx()[0], c2.rx()[0]]
    else:
        out['tx'] = c1.tx(std(0x321), 0xc0ffee00)
        out['rx2'] = c2.rx()
        out['raw'] = c2.mrd(0x1400 + 0x208)
        out['tx2'] = c2.tx(std(0x322), 0x77)
        out['rx1'] = c1.rx()
print(json.dumps(out))
'''



def test_dk2_default():
    """U425: the DK2 FDCANs alone (O10), IRQs on SPIs 19/21, 20/22."""
    out = run_child(CHILD_DK2, os.environ.get(SVD_ENV, ''), 'null')
    assert out['types'] == [dk2.FDCAN_TYPE, dk2.FDCAN_TYPE,
                            'pyqemu-regblock'], out
    assert [[t, o, r.startswith('/machine/fdcan_mram'), b]
            for t, o, r, b in out['props']] == [[True, 0, True, None],
                                                [False, 0, True, None]], out
    assert out['kclk'] == [24_000_000] * 2, out
    assert out['can_buses'] == [], out
    assert out['crel'] == [CREL_RESET, 0x87654321, CREL_RESET], out
    assert out['ack1'] == TX_DONE and out['ack2'] == TX_DONE, out
    assert out['rx'] == [0, 0], out


test_dk2_default.machine = True
test_dk2_default.skip = _skip_svd


def test_dk2_shared_bus():
    """U425: FDCAN1 -> FDCAN2 on one bus through the shared RAM."""
    can = {'fdcan1': {'bus': 'can0'}, 'fdcan2': {'bus': 'can0'}}
    out = run_child(CHILD_DK2, os.environ.get(SVD_ENV, ''), json.dumps(can))
    assert [[t, o, r.startswith('/machine/fdcan_mram'), b]
            for t, o, r, b in out['props']] == [
        [True, 0, True, '/objects/can0'],
        [False, 0, True, '/objects/can0']], out
    assert out['can_buses'] == ['can0'], out
    assert out['tx'] == TX_DONE, out
    # the element went to FDCAN2's slice (0x1400 + 0x200), set by the
    # guest, not by a fixed mram-offset
    assert out['rx2'] == [1, 0x321 << 18, 0xc0ffee00], out
    assert out['raw'] == 0xc0ffee00, out
    assert out['tx2'] == TX_DONE, out
    assert out['rx1'] == [1, 0x322 << 18, 0x77], out


test_dk2_shared_bus.machine = True
test_dk2_shared_bus.skip = _skip_svd


# The FDCAN interrupt lines on the DK2 GIC, read by a guest: a host
# (main-thread) read of the 2-CPU GIC distributor has no current_cpu
# (qemu:U407), so an A32 program at ROM address 0 does it.  CPU1 spins;
# CPU0 (Secure SVC, MMU off) programs each controller alone (INIT/CCE,
# one Tx buffer at its Linux element offset, IE.TCE, TXBTIE), requests
# the buffer (a virtual acknowledge sets IR.TC), and stores
# GICD_ISPENDR1 (SPIs 0..31) with the event on interrupt line 0 (ILE
# 1), then on line 1 (ILS.TCL, ILE 2), then none; the results land in
# SYSRAM.
FDCAN_IRQ_RESULT = 0x2FFC_0100
FDCAN_IRQ_DONE = 0x600d


def _movw(rd, imm):
    return 0xe3000000 | (imm >> 12 & 0xf) << 16 | rd << 12 | imm & 0xfff


def _movt(rd, imm):
    return 0xe3400000 | (imm >> 12 & 0xf) << 16 | rd << 12 | imm & 0xfff


def _li(rd, value):
    return [_movw(rd, value & 0xffff), _movt(rd, value >> 16)]


def _str(rt, rn, off):
    return 0xe5800000 | rn << 16 | rt << 12 | off


def _ldr(rt, rn, off):
    return 0xe5900000 | rn << 16 | rt << 12 | off


def fdcan_irq_program():
    """The A32 program (words) of the FDCAN interrupt-line scenario."""
    body = []
    k = 0

    def reg(off, value):
        body.extend(_li(3, value) + [_str(3, 1, off)])

    def record():
        nonlocal k
        body.extend([_ldr(3, 2, 0), _str(3, 4, k)])
        k += 4

    body += _li(4, FDCAN_IRQ_RESULT) + _li(2, dk2.GIC_BASE + 0x1204)
    record()
    for base, sa in ((0x4400_E000, 0), (0x4400_F000, 0x1400)):
        body += _li(1, base)
        reg(0x18, 3)                            # CCCR INIT | CCE
        reg(0xc0, (sa + 0x900) | 1 << 16)       # TXBC: one Tx buffer
        reg(0x18, 0)                            # CCCR: run
        body += _li(5, 0x4401_1000 + sa + 0x900)
        for i, v in enumerate((0x7 << 18, 4 << 16, 0x11223344, 0)):
            body += _li(3, v) + [_str(3, 5, 4 * i)]
        reg(0x54, 1 << 9)                       # IE.TCE
        reg(0xe0, 1)                            # TXBTIE
        reg(0x5c, 1)                            # ILE.EINT0
        reg(0xd0, 1)                            # TXBAR
        record()
        reg(0x58, 1 << 9)                       # ILS.TCL: line 1
        reg(0x5c, 2)                            # ILE.EINT1
        record()
        reg(0x5c, 0)
        record()
    body += _li(3, FDCAN_IRQ_DONE) + [_str(3, 4, k)]
    head = [0xee100fb0,     # mrc p15, 0, r0, c0, c0, 5 (MPIDR)
            0xe20010ff,     # and r1, r0, #0xff
            0xe3510000]     # cmp r1, #0
    # bne hang: the branch at word 3 to the word after the body
    hang = len(head) + 1 + len(body)
    head.append(0x1a000000 | (hang - 3 - 2) & 0xffffff)
    return head + body + [0xeafffffe]   # hang: b .


def _fdcan_irq_build(m, source=''):
    """Spawned child build: the DK2 IR, the A32 program in the ROM."""
    # pylint: disable=import-outside-toplevel
    import struct
    from pyqemu.construct import IRBuilder
    from pyqemu.peripheral import Attrs
    words = fdcan_irq_program()
    b = IRBuilder(dk2.prepare_machine(dk2.load_svd(local=source or None)),
                  warn=None)
    b(m)
    b.result.views['secure'].write(
        0, struct.pack(f'<{len(words)}I', *words),
        attrs=Attrs(secure=True, debug=True))


def test_dk2_irq_lines():
    """U425: FDCAN1 IT0/IT1 on SPIs 19/21, FDCAN2 IT0/IT1 on 20/22."""
    # pylint: disable=import-outside-toplevel
    import re
    import time
    import pyqemu.board as board
    target = MODULE.split('_qemu_', 1)[-1]
    n = 8
    with board.Machine.spawn(
            target, 'test_can:_fdcan_irq_build', cpus=2,
            pythonpath=[PKGDIR, SRCROOT, TESTS],
            build_args={'source': os.environ.get(SVD_ENV, '')}) as p:
        deadline = time.monotonic() + 60
        while True:
            out = p.qmp('human-monitor-command', **{
                'command-line': f'xp /{n}wx {FDCAN_IRQ_RESULT:#x}'})
            words = [int(x, 16)
                     for x in re.findall(r'0x([0-9a-fA-F]+)', out)]
            assert len(words) == n, out
            if words[n - 1] == FDCAN_IRQ_DONE:
                break
            assert time.monotonic() < deadline, out
            time.sleep(0.05)
    assert p.exitcode == 0, p.output
    assert not any(r in (p.output or '') for r in SANITIZER_REPORTS), \
        p.output
    spis = [[i for i in (19, 20, 21, 22) if w >> i & 1]
            for w in words[:n - 1]]
    assert spis == [[], [19], [21], [], [20], [22], []], (spis, words)


test_dk2_irq_lines.machine = True
test_dk2_irq_lines.skip = _skip_svd


def test_dk2_spawn():
    """U425: the can= spawn override through Machine.spawn build_args."""
    # pylint: disable=import-outside-toplevel
    import pyqemu.board as board
    target = MODULE.split('_qemu_', 1)[-1]
    can = {'fdcan1': {'bus': 'can0'}, 'fdcan2': {'bus': 'can0'}}
    with board.Machine.spawn(
            target, 'pyqemu.machines.stm32mp157c_dk2:build', cpus=2,
            pythonpath=[PKGDIR, SRCROOT, TESTS],
            build_args={'can': can}) as p:
        links = [p.qmp('qom-get', path=f'/machine/{d}', property='canbus')
                 for d in ('fdcan1', 'fdcan2')]
        objs = sorted(x['name'] for x in p.qmp('qom-list', path='/objects')
                      if x['type'].startswith('child<'))
        typ = p.qmp('qom-get', path='/objects/can0', property='type')
    assert p.exitcode == 0, p.output
    assert not any(r in (p.output or '') for r in SANITIZER_REPORTS), \
        p.output
    assert links == ['/objects/can0'] * 2, links
    assert 'can0' in objs, objs
    assert typ == 'can-bus', typ


test_dk2_spawn.machine = True
test_dk2_spawn.skip = _skip_svd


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
