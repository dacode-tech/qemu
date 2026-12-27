#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# The G3 link port of a Python peripheral (U217, D44): a register access
# and an interrupt between two spawned pyqemu-board children over the
# real link endpoint (interconnect-protocol.md, U217 record).
#
# - LinkPort and the LINK_PORTS/IRQ_OUTPUTS checks of pyqemu.peripheral
#   and Machine.add_peripheral's pre-QEMU checks, without QEMU;
# - two children (Machine.spawn, link=, peer_id=), each hosting a
#   link_build.Bridge peripheral, one pyqemu.link.Coordinator in this
#   process linking A's "br.irq" with B's "br.irq" and A's "br.bus"
#   (an mmio initiator) with B's "br.regs" (B's register region):
#   A's guest makes a remote MMIO write and read of B's register
#   (served on B's link thread under the BQL by B's region dispatch), a
#   remote read outside B's region (a bus error back to A's guest),
#   then rings the doorbell: a link IRQ level event raises B's IRQ
#   output into B's CPU, B's guest ISR acks B's peripheral over MMIO,
#   which lowers the line and answers with a level back to A; A drops
#   its request and waits for B to withdraw the answer.  Both guests'
#   results are read over QMP (RAM and the peripherals' registers);
#   both children exit 0 without sanitizer reports, and the
#   coordinator relayed the traffic.
# - U300: in child A a C device (a PL061 driven by A's guest) drives
#   the GPIO inputs of a Python peripheral that forwards each edge on a
#   gpio link port; child B's peripheral receives the four edges in
#   order, each stamped with a non-zero, non-decreasing virtual time;
# - link DOWN under a running child (the coordinator closes while A's
#   guest writes B's register in a loop): A's later writes complete as
#   errors, the machine keeps running and quits cleanly;
# - one local machine (fresh child): set_level() inside a callback reads
#   no clock (the trampoline stamps the event), the bounded service
#   queue (PORT_QUEUE_MAX) and its drop counts, a level set in realize()
#   committed only after the machine-ready reset, one live binding per
#   instance, the handle cleared and no reference kept after destroy
#   and close.
#
# No hand-built peer, no test-only hook: both endpoints are the ones
# Machine.spawn builds.  Run it with the build tree's pyvenv (protobuf
# installed, e.g. "meson compile pyvenv_pyqemu_group", and the schema
# generated: "meson compile pyqemu-link-schema"); on an ASan/UBSan
# build preload the runtime as tests/pyqemu/meson.build does (the
# children inherit it):
#
#   LD_PRELOAD=$(cc -print-file-name=libasan.so) \
#   ASAN_OPTIONS=detect_leaks=0:abort_on_error=1 \
#   UBSAN_OPTIONS=halt_on_error=1:print_stacktrace=1 \
#       <build>/pyvenv/bin/python3 tests/pyqemu/test_link_port.py \
#       --pkgdir <build>/pyqemu --gendir <build> [--module qemu._qemu_arm]
#
# or with pytest and PYQEMU_PKGDIR / PYQEMU_LINK_GENDIR set.  Without
# the protobuf runtime or a generated schema the machine scenarios skip
# (exit 77 without pytest); without PYQEMU_PKGDIR or with a non-Arm
# module they skip too.

import argparse
import json
import os
import re
import subprocess
import sys
import threading
import time
import traceback

try:
    import pytest
except ImportError:  # the meson run
    pytest = None

PKGDIR = os.environ.get('PYQEMU_PKGDIR')
GENDIR = os.environ.get('PYQEMU_LINK_GENDIR')
MODULE = os.environ.get('PYQEMU_MODULE', 'qemu._qemu_arm')
TESTS = os.path.dirname(os.path.abspath(__file__))
SRCROOT = os.path.dirname(os.path.dirname(TESTS))
for _path in (SRCROOT, os.path.join(SRCROOT, 'python'), TESTS):
    if _path not in sys.path:
        sys.path.append(_path)

# pylint: disable=wrong-import-position
import link_build as lb  # noqa: E402  (pure Python)
from pyqemu import peripheral as pp  # noqa: E402

SANITIZER_REPORTS = ('ERROR: AddressSanitizer', 'ERROR: LeakSanitizer',
                     'runtime error:')
TIMEOUT = 120

link = None     # pyqemu.link, once the runtime is known


def _target():
    return MODULE.split('_qemu_', 1)[-1]


def _machine_reason():
    global link  # pylint: disable=global-statement
    try:
        import google.protobuf  # noqa: F401  pylint: disable=unused-import
    except ImportError as exc:
        return f'no protobuf runtime: {exc}'
    if not GENDIR:
        return 'PYQEMU_LINK_GENDIR (or --gendir) is not set'
    # pylint: disable=import-outside-toplevel
    import pyqemu.link as link_mod
    try:
        link_mod.load_schema(GENDIR)
    except link_mod.SchemaUnavailable as exc:
        return f'no schema: {exc}'
    link = link_mod
    if not PKGDIR:
        return 'PYQEMU_PKGDIR (the <build>/pyqemu directory) is not set'
    if _target() not in ('arm', 'aarch64'):
        return 'the scenarios use an Arm CPU'
    return None


def machine(fn):
    fn.machine = True
    if pytest is not None:
        reason = _machine_reason()
        fn = pytest.mark.skipif(reason is not None, reason=str(reason))(fn)
    return fn


def raises(exc, fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except exc:
        return True
    return False


# --- The declarations, without QEMU ----------------------------------------

def test_link_port_descriptors():
    lp = pp.LinkPort('irq', 'irq', 'inout', 2)
    assert (lp.serves, lp.sends) == (True, True)
    assert pp.LinkPort('bus', 'mmio', 'out').sends
    assert not pp.LinkPort('bus', 'mmio', 'out').serves
    assert pp.LinkPort('r', 'mmio', 'in', region=0).region == 0
    assert pp.LinkPort('r', 'mmio', 'inout', region='regs').serves
    for args, kwargs, exc in (
            (('', 'irq', 'in', 1), {}, ValueError),
            (('a/b', 'irq', 'in', 1), {}, ValueError),
            (('a', 'uart', 'in', 1), {}, ValueError),
            (('a', 'mem', 'in'), {'region': 0}, ValueError),
            (('a', 'irq', 'both', 1), {}, ValueError),
            (('a', 'irq', 'in', 0), {}, ValueError),
            (('a', 'irq', 'in', 1 << 32), {}, ValueError),
            (('a', 'irq', 'in', True), {}, TypeError),
            (('a', 'irq', 'in', 1), {'region': 0}, ValueError),
            (('a', 'mmio', 'in', 4), {'region': 0}, ValueError),
            (('a', 'mmio', 'in'), {}, ValueError),
            (('a', 'mmio', 'out'), {'region': 0}, ValueError),
            (('a', 'mmio', 'in'), {'region': 1.0}, TypeError),
            (('a', 'mmio', 'in'), {'region': True}, TypeError)):
        assert raises(exc, pp.LinkPort, *args, **kwargs), (args, kwargs)
    assert isinstance(pp.LinkPort('a', 'gpio', 'out', 3), pp.LinkPort)

    class Two(pp.Peripheral):
        REGIONS = (pp.MMIORegion('a', 0x10), pp.MMIORegion('b', 0x10))

        def reset(self, kind):
            pass

    def ports(*decl, irqs=0):
        obj = Two()
        obj.LINK_PORTS = decl
        obj.IRQ_OUTPUTS = irqs
        regions = pp._regions(obj)  # pylint: disable=protected-access
        pp._irq_outputs(obj)  # pylint: disable=protected-access
        return pp._link_ports(obj, regions)  # pylint: disable=W0212

    assert ports(pp.LinkPort('x', 'mmio', 'in', region='b'),
                 pp.LinkPort('y', 'mmio', 'in', region=0),
                 pp.LinkPort('z', 'irq', 'out', 1))[:2] == (
        (pp.LinkPort('x', 'mmio', 'in', region='b'), 1),
        (pp.LinkPort('y', 'mmio', 'in', region=0), 0))
    assert raises(ValueError, ports, pp.LinkPort('x', 'mmio', 'in',
                                                 region='c'))
    assert raises(ValueError, ports, pp.LinkPort('x', 'mmio', 'in',
                                                 region=2))
    assert raises(ValueError, ports, pp.LinkPort('x', 'irq', 'in', 1),
                  pp.LinkPort('x', 'gpio', 'in', 1))
    assert raises(TypeError, ports, ('x', 'irq', 'in', 1))
    assert raises(ValueError, ports, *[pp.LinkPort(f'p{i}', 'irq', 'in', 1)
                                       for i in range(pp.MAX_LINK_PORTS + 1)])
    assert raises(ValueError, ports, irqs=pp.MAX_IRQ_OUTPUTS + 1)
    assert raises(ValueError, ports, irqs=-1)
    assert raises(TypeError, ports, irqs=1.0)
    assert len(ports(irqs=pp.MAX_IRQ_OUTPUTS)) == 0
    obj = Two()
    obj.LINK_PORTS = 'x'
    assert raises(TypeError, pp._link_ports, obj, ())  # pylint: disable=W0212


def test_link_port_attrs():
    # D72: the Attrs template of a serving mmio port, checked without QEMU
    tmpl = pp.Attrs(secure=True, requester_id=0xffff, space=3, pid=0xff,
                    address_type=1, user=True, memory=True, debug=True)
    for d in ('in', 'inout'):
        assert pp.LinkPort('r', 'mmio', d, region=0, attrs=tmpl).attrs is tmpl
    assert pp.LinkPort('r', 'mmio', 'in', region=0).attrs is None
    assert pp.LinkPort('r', 'mmio', 'in', region=0,
                       attrs=pp.Attrs()).attrs == pp.Attrs()
    for args, kwargs, exc in (
            # not an Attrs
            (('r', 'mmio', 'in'), {'region': 0, 'attrs': {'secure': True}},
             TypeError),
            (('r', 'mmio', 'in'), {'region': 0, 'attrs': 1}, TypeError),
            # not a serving mmio port
            (('r', 'mmio', 'out'), {'attrs': pp.Attrs()}, ValueError),
            (('r', 'irq', 'in', 1), {'attrs': pp.Attrs()}, ValueError),
            (('r', 'gpio', 'inout', 1), {'attrs': pp.Attrs()}, ValueError),
            # out of the MemTxAttrs bitfields, or of the wrong type
            (('r', 'mmio', 'in'), {'region': 0,
                                   'attrs': pp.Attrs(requester_id=1 << 16)},
             ValueError),
            (('r', 'mmio', 'in'), {'region': 0,
                                   'attrs': pp.Attrs(requester_id=-1)},
             ValueError),
            (('r', 'mmio', 'in'), {'region': 0, 'attrs': pp.Attrs(space=4)},
             ValueError),
            (('r', 'mmio', 'in'), {'region': 0, 'attrs': pp.Attrs(pid=256)},
             ValueError),
            (('r', 'mmio', 'in'), {'region': 0,
                                   'attrs': pp.Attrs(address_type=2)},
             ValueError),
            (('r', 'mmio', 'in'), {'region': 0,
                                   'attrs': pp.Attrs(secure=1)}, TypeError),
            (('r', 'mmio', 'in'), {'region': 0,
                                   'attrs': pp.Attrs(requester_id=True)},
             TypeError),
            (('r', 'mmio', 'in'), {'region': 0,
                                   'attrs': pp.Attrs(pid=1.0)}, TypeError),
            # unspecified is the absence of a template
            (('r', 'mmio', 'in'), {'region': 0,
                                   'attrs': pp.Attrs(unspecified=True)},
             ValueError)):
        assert raises(exc, pp.LinkPort, *args, **kwargs), (args, kwargs)
    # the handle carries the template with the port
    h = pp.PeripheralHandle('x', 0, (pp.LinkPort('r', 'mmio', 'in', region=0,
                                                 attrs=tmpl),))
    assert h.link_ports[0].attrs is tmpl


def test_handle_without_link():
    # the handle alone, as Machine.add_peripheral makes it: levels are
    # pure Python, link operations are checked, then dropped and
    # counted without a link service
    h = pp.PeripheralHandle('br', 2, lb.Bridge.LINK_PORTS)
    assert (h.irq_outputs, h.linked, h.irq(1)) == (2, False, False)
    h.set_irq(1, 5)
    assert h.irq(1) is True
    assert h._levels == [False, True]  # pylint: disable=W0212
    assert raises(ValueError, h.set_irq, 2, 1)
    assert raises(TypeError, h.set_irq, True, 1)
    h.set_level('irq', 0, True)
    h.mmio_write('bus', 0x20, 4, 0xffffffff)
    h.mmio_read('bus', 0x20, 2, lambda v, e: None)
    assert h.stats == {'queued': 0, 'sent': 0, 'dropped': 3, 'failed': 0}
    assert raises(KeyError, h.set_level, 'nope', 0, True)
    assert raises(ValueError, h.set_level, 'irq', 1, True)
    assert raises(ValueError, h.set_level, 'regs', 0, True)  # not a line
    assert raises(ValueError, h.mmio_read, 'regs', 0, 4, print)  # serves
    assert raises(ValueError, h.mmio_read, 'bus', 0, 3, print)
    assert raises(ValueError, h.mmio_read, 'bus', -1, 4, print)
    assert raises(ValueError, h.mmio_read, 'bus', 1 << 64, 4, print)
    assert raises(TypeError, h.mmio_read, 'bus', 0, 4, None)
    assert raises(ValueError, h.mmio_write, 'bus', 0, 1, 0x100)
    assert raises(TypeError, h.mmio_write, 'bus', 0, 4, 1, done=3)
    assert raises(TypeError, h.set_level, 1, 0, True)
    assert h.stats['dropped'] == 3


# --- Two spawned children over the real endpoint ----------------------------

def board():
    # pylint: disable=import-outside-toplevel
    import pyqemu.board
    return pyqemu.board


def spawn(coord, peer_id, build, **opts):
    return board().Machine.spawn(_target(), f'link_build:{build}',
                                 link=coord, peer_id=peer_id,
                                 pythonpath=[PKGDIR, TESTS],
                                 launch_timeout=TIMEOUT,
                                 shutdown_timeout=TIMEOUT, **opts)


def xp(p, addr):
    """One 32-bit word at the guest physical addr, read over QMP (HMP
    xp: RAM, or a peripheral register through its read callback)."""
    out = p.qmp('human-monitor-command',
                **{'command-line': f'xp /1wx {addr:#x}'})
    return int(re.search(r':\s*(0x[0-9a-f]+)', out).group(1), 16)


def wait_for(pred, timeout=TIMEOUT, what='condition'):
    end = time.monotonic() + timeout
    while not pred():
        if time.monotonic() > end:
            raise AssertionError(f'timeout waiting for {what}')
        time.sleep(0.02)


def check_exit(p, code=0):
    assert p.exitcode == code, (p.exitcode, p.output)
    assert not any(r in (p.output or '') for r in SANITIZER_REPORTS), \
        p.output


def no_extension():
    assert not [n for n in sys.modules if n.startswith('qemu._qemu_')]


def link_threads():
    return [t for t in threading.enumerate()
            if t.name.startswith('link-') and t.is_alive()]


@machine
def test_register_access_and_interrupt():
    # U217's verify: a two-instance test exchanges a register access and
    # an interrupt through the real link endpoint
    coord = link.Coordinator()
    coord.connect('a', 'br.irq', 'b', 'br.irq')
    coord.connect('a', 'br.bus', 'b', 'br.regs')
    a = b = None
    try:
        # B first: its ports are bound when A's guest starts using them
        b = spawn(coord, 'b', 'target')
        sb = coord.wait_peer('b', 10)
        a = spawn(coord, 'a', 'initiator')
        sa = coord.wait_peer('a', 10)
        base = lb.BASE
        wait_for(lambda: xp(a, lb.RESULT) == lb.MAGIC, what="A's result")
        # the register access: A's remote write reached B's SCRATCH[0]
        # through B's region dispatch, A's remote read returned it, a
        # read outside B's region was a bus error
        # B's accesses with unspecified attributes, read first: the two
        # link accesses (the failed read never reached the peripheral)
        # and this monitor read itself (B's guest's are specified)
        assert xp(b, base + 0x44) == 3
        assert xp(a, lb.RESULT + 4) == 0x12345678
        assert xp(a, lb.RESULT + 8) == 1
        assert xp(b, base + 0x20) == 0x12345678
        # the interrupt: B's ISR ran once and acked once, B's IRQ
        # output is low again, B saw the request and its withdrawal,
        # A saw "done" and its withdrawal; every event carried a
        # virtual time
        wait_for(lambda: xp(b, lb.RESULT) == 1, what="B's ISR")
        assert xp(b, base + 0x0c) == 1                  # ACKS
        assert xp(b, base + 0x4c) == 0                  # IRQ output
        assert xp(b, base + 0x40) == 2                  # EVENTS
        assert xp(a, base + 0x40) == 2
        assert xp(a, base + 0x04) & 1 == 0              # done withdrawn
        assert xp(a, base + 0x1c) == 1                  # RERR
        assert xp(a, base + 0x48) == 1 and xp(b, base + 0x48) == 1
        # the coordinator relayed both kinds
        assert sa.stats['rx'] > 0 and sb.stats['rx'] > 0
        assert a.qmp('query-status')['status'] == 'running'
        assert b.qmp('query-status')['status'] == 'running'
        a.close()
        b.close()
        check_exit(a)
        check_exit(b)
        # no port service failure, and the service thread was joined
        assert 'link port service' not in a.output + b.output
        no_extension()
    finally:
        for p in (a, b):
            if p is not None:
                p.kill()
        coord.close()
    assert not link_threads(), link_threads()


def hmp(p, line):
    return p.qmp('human-monitor-command', **{'command-line': line})


def qom_get(p, path, prop):
    return p.qmp('qom-get', path=path, property=prop)


@machine
def test_served_attrs_through_gate():
    # D72 over the real endpoint: the register access of
    # test_register_access_and_interrupt, with child B's "regs" port
    # serving with an Attrs template (secure, requester_id 0x42) and
    # child A's link window (its Bridge) mapped only behind a
    # pyqemu-attrs-gate that passes secure accesses and blocks
    # non-secure ones.  A's guest (Secure SVC) reaches its window and
    # the link through the gate; B's peripheral sees the served write
    # with the template, not unspecified; A's monitor (unspecified, so
    # non-secure) is blocked by the gate and never reaches the window.
    coord = link.Coordinator()
    coord.connect('a', 'br.irq', 'b', 'br.irq')
    coord.connect('a', 'br.bus', 'b', 'br.regs')
    a = b = None
    try:
        b = spawn(coord, 'b', 'target_attrs')
        coord.wait_peer('b', 10)
        a = spawn(coord, 'a', 'initiator_gated')
        coord.wait_peer('a', 10)
        base = lb.BASE
        wait_for(lambda: xp(a, lb.RESULT) == lb.MAGIC, what="A's result")
        # B: the served write carried the port's template; only this
        # monitor read itself is unspecified (the link accesses are not)
        assert xp(b, base + 0x44) == 1
        assert xp(b, base + 0x50) == 1 | 0x42 << 16
        assert xp(b, base + 0x20) == 0x12345678
        # A: the guest's remote write/read and the bus error went
        # through the gate (RESULT+4 the value read, +8 RERR)
        assert xp(a, lb.RESULT + 4) == 0x12345678
        assert xp(a, lb.RESULT + 8) == 1
        wait_for(lambda: xp(b, lb.RESULT) == 1, what="B's ISR")
        forwarded = qom_get(a, '/machine/gate', 'forwarded')
        assert forwarded > 0
        assert qom_get(a, '/machine/gate', 'blocked') == 0
        # the monitor's non-secure read is blocked before the window
        assert 'Cannot access memory' in hmp(a, f'xp /1wx {base + 0x1c:#x}')
        assert qom_get(a, '/machine/gate', 'blocked') == 1
        assert qom_get(a, '/machine/gate', 'forwarded') == forwarded
        a.close()
        b.close()
        check_exit(a)
        check_exit(b)
        assert 'link port service' not in a.output + b.output
        no_extension()
    finally:
        for p in (a, b):
            if p is not None:
                p.kill()
        coord.close()
    assert not link_threads(), link_threads()


@machine
def test_c_gpio_output_to_link():
    # U300's verify over the real endpoint: in child A a C device (a
    # PL061 driven by A's guest) drives the GPIO inputs of a Python Tap,
    # whose gpio_input forwards each edge on its "lines" gpio port; the
    # coordinator relays them to child B's Sink, which sees the four
    # edges in order, each with a non-zero virtual time, none earlier
    # than the one before
    coord = link.Coordinator()
    coord.connect('a', 'tap.lines', 'b', 'sink.lines')
    a = b = None
    try:
        b = spawn(coord, 'b', 'gpio_sink')
        coord.wait_peer('b', 10)
        a = spawn(coord, 'a', 'gpio_source')
        coord.wait_peer('a', 10)
        wait_for(lambda: xp(a, lb.RESULT) == lb.MAGIC, what="A's guest")
        wait_for(lambda: xp(b, lb.BASE) >= 4, what="B's events")
        assert xp(a, lb.TAP_BASE) == 4                  # A's Tap: 4 edges
        assert xp(a, lb.TAP_BASE + 4) == 0              # inputs low again
        # (line, level): (0, 1), (0, 0), (1, 1), (1, 0), two bits each
        assert xp(b, lb.BASE + 4) == 0b_01_11_00_10
        assert xp(b, lb.BASE) == 4
        assert xp(b, lb.BASE + 8) == 1                  # the stamps
        assert xp(b, lb.BASE + 0xc) == 0
        a.close()
        b.close()
        check_exit(a)
        check_exit(b)
        assert 'link port service' not in a.output + b.output
        assert 'raised' not in a.output + b.output
        no_extension()
    finally:
        for p in (a, b):
            if p is not None:
                p.kill()
        coord.close()
    assert not link_threads(), link_threads()


@machine
def test_event_applied_time_advisory():
    # U301 (D46) in performance (advisory) mode, both peers spawned: the
    # U300 path (A's guest -> PL061 -> Tap -> "lines") reaches B's Sink,
    # whose link_event gets applied_ns, B's virtual time read under its
    # BQL when the event was applied (non-zero, non-decreasing).  B's
    # advisory CLOCK heartbeat reports events_late and max_lateness_ns
    # exactly as those application times give them (an event applied
    # after its stamp is late; one applied before it, early, is not
    # counted).  The two children's virtual clocks are independent, so
    # the test does not assert whether the events are late; it asserts
    # only that the reports match the application times.
    # pylint: disable=import-outside-toplevel
    from pyqemu.sync import SyncPolicy
    coord = link.Coordinator(sync=SyncPolicy('performance'),
                             heartbeat_ms=200)
    coord.connect('a', 'tap.lines', 'b', 'sink.lines')
    a = b = None
    try:
        b = spawn(coord, 'b', 'gpio_sink')
        coord.wait_peer('b', 10)
        a = spawn(coord, 'a', 'gpio_source')
        coord.wait_peer('a', 10)
        wait_for(lambda: xp(a, lb.RESULT) == lb.MAGIC, what="A's guest")
        wait_for(lambda: xp(b, lb.BASE) >= 4, what="B's events")
        assert xp(b, lb.BASE) == 4
        assert xp(b, lb.BASE + 8) == 1                  # the stamps
        assert xp(b, lb.BASE + 0x10) == 1               # applied_ns
        late = xp(b, lb.BASE + 0x14)
        worst = xp(b, lb.BASE + 0x18) | xp(b, lb.BASE + 0x1c) << 32

        def reported():
            peer = coord.time_status()['peers'].get('b') or {}
            return (peer.get('events_late'),
                    peer.get('max_lateness_ns')) == (late, worst)
        # a heartbeat CLOCK after the fourth event (200 ms interval)
        wait_for(reported, 30, "B's CLOCK")
        a.close()
        b.close()
        check_exit(a)
        check_exit(b)
        assert 'raised' not in a.output + b.output
    finally:
        for p in (a, b):
            if p is not None:
                p.kill()
        coord.close()
    assert not link_threads(), link_threads()


@machine
def test_link_down_then_quit():
    # link DOWN under a running child: A's guest writes B's register in
    # a loop through the link; once the writes arrive, the coordinator
    # closes, so A's next remote writes fail (done(None, LinkDown): RERR
    # grows), the machine keeps running (advisory) and quits cleanly
    # (the port service stopped and joined with the BQL released)
    coord = link.Coordinator()
    coord.connect('a', 'br.bus', 'b', 'br.regs')
    a = b = None
    try:
        b = spawn(coord, 'b', 'target')
        coord.wait_peer('b', 10)
        a = spawn(coord, 'a', 'writer')
        coord.wait_peer('a', 10)
        base = lb.BASE
        wait_for(lambda: xp(b, base + 0x20) >= 3, what='remote writes')
        assert xp(a, base + 0x1c) == 0          # no failure while up
        coord.close()
        wait_for(lambda: xp(a, base + 0x1c) >= 1, what='failed writes')
        sent = xp(b, base + 0x20)
        time.sleep(0.2)
        assert xp(b, base + 0x20) == sent       # nothing arrives any more
        assert a.qmp('query-status')['status'] == 'running'
        a.close()
        b.close()
        check_exit(a)
        check_exit(b)
        assert 'link port service' not in a.output + b.output
    finally:
        for p in (a, b):
            if p is not None:
                p.kill()
        coord.close()


# --- The service queue, the event stamps and the binding lifetime ----------

def run_child(body, timeout=180):
    """One local machine in a fresh child (Machine.local initializes QEMU
    once per process); its last stdout line is JSON."""
    env = dict(os.environ)
    env['PYTHONPATH'] = os.pathsep.join(
        [PKGDIR, SRCROOT, os.path.join(SRCROOT, 'python'), TESTS])
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    proc = subprocess.run([sys.executable, '-c', body, _target(), GENDIR],
                          env=env, cwd=PKGDIR, check=False,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, timeout=timeout)
    assert proc.returncode == 0, (
        f'child exited with {proc.returncode}:\n{proc.stderr}')
    assert not any(r in proc.stderr for r in SANITIZER_REPORTS), proc.stderr
    out = json.loads(proc.stdout.splitlines()[-1])
    out['_stderr'] = proc.stderr
    return out


@machine
def test_queue_stamps_and_lifetime():
    # Review round of U217:
    # - set_level() inside a callback reads no clock: the trampoline
    #   stamps the event with the virtual time when the callback returns
    #   (a service clock called inside a callback is recorded); outside
    #   a callback the service clock stamps it;
    # - the service queue holds PORT_QUEUE_MAX operations, the rest are
    #   dropped and counted; after stop() posts are dropped too, and the
    #   queued ones end dropped (one terminal count each);
    # - a level set in realize() is not committed before build connects
    #   the output; it is committed after the machine-ready reset;
    # - one live binding per instance: a second add_peripheral() is
    #   refused before QEMU and the first binding keeps working; the
    #   handle is cleared when the binding is released (destroy, close)
    #   and the machine keeps no reference (weakrefs dead).
    out = run_child(r'''
import gc, json, sys, weakref
import link_build as lb
import pyqemu.link as pl
from pyqemu.board import *
from pyqemu.board import _PortService
pl.load_schema(sys.argv[2])
target = sys.argv[1]
out = {}
clock_calls = []


class Early(lb.IrqRegs):
    def realize(self):
        self.handle.set_irq(1, True)

    def reset(self, kind):
        self.resets.append(kind.name)       # leaves the lines alone


br = lb.Bridge('initiator')
gone = lb.Bridge('initiator')
early = Early()
refs = {'gone': weakref.ref(gone)}
devs = {}


def build(m):
    cpu = m.add_cpu(lb.CPU_TYPE)
    m.add_ram('sram', 0, 0x1_0000)
    d = devs['br'] = m.add_peripheral(br, name='br', base=lb.BASE)
    out['double'] = []
    for kw in ({'name': 'br2', 'base': lb.BASE + 0x1000},
               {'name': 'br'}):            # the second would also fail
        try:
            m.add_peripheral(br, **kw)
            out['double'].append('ok')
        except ValueError as e:
            out['double'].append('bound to a device already' in str(e))
    out['still'] = br.handle is not None and d.realized
    g = m.add_peripheral(gone, name='gone', base=lb.BASE + 0x2000)
    g.destroy()
    out['gone_handle'] = gone.handle
    out['linked_after_destroy'] = [e[0] for e in m._linked]
    e = devs['early'] = m.add_peripheral(early, name='early',
                                         base=lb.BASE + 0x3000)
    out['early_built'] = m._ext._peripheral_irq_level(e.handle, 1)
    e.irq_out[1].connect(cpu._gpio_in(1))
    out['rebind'] = m.add_peripheral(gone, name='gone2',
                                     base=lb.BASE + 0x4000).path


m = Machine.local(target, build)
ext = m._ext
dev, early_dev = devs.pop('br'), devs.pop('early')
out['early_ready'] = ext._peripheral_irq_level(early_dev.handle, 1)
svc = _PortService(m, 'x')


def clock():
    clock_calls.append(ext._in_peripheral_callback())
    return 1234


svc.clock = clock
br.handle._service = svc                    # attached, thread not started
now = ext._virtual_clock_now()
# the double add left the first binding alone: a level set on br's
# handle is committed on dev by dev's next callback (this write)
br.handle.set_irq(0, True)
m.memory.write(lb.BASE, (1).to_bytes(4, 'little'))
out['first_irq'] = ext._peripheral_irq_level(dev.handle, 0)
q = [svc._queue.get_nowait() for _ in range(svc._pending)]
svc._pending = 0
out['in_cb'] = [[it[0], it[2], it[3], it[4] == now] for _, it in q]
br.handle.set_level('irq', 0, False)        # outside a callback
q = [svc._queue.get_nowait() for _ in range(svc._pending)]
svc._pending = 0
out['out_cb'] = [it[4] for _, it in q]
out['clock_calls'] = list(clock_calls)
# the queue bound
for i in range(PORT_QUEUE_MAX + 5):
    br.handle.mmio_write('bus', 0x20, 4, i)
out['bound'] = [svc._pending, svc.stats['overflow'],
                dict(br.handle.stats)]
svc.stop()
br.handle._service = svc                    # a post racing the stop
br.handle.set_level('irq', 0, True)
out['after_stop'] = dict(br.handle.stats)
svc._started = True                         # drain as the thread would
svc._queue.put((None, None))
svc._run()
out['drained'] = dict(br.handle.stats)
out['drained_left'] = [svc._pending, svc._queue.empty()]
# post() racing stop(): a poster thread against a stop in the middle;
# every accepted post is before the stop mark (both under _lock), so
# the drain gives each one exactly one terminal count
import threading
svc2 = _PortService(m, 'y')
svc2.clock = lambda: 1
svc2._started = True                        # the thread is _run() below
br.handle._service = svc2
before = dict(br.handle.stats)
N = 3000
go = threading.Event()


def poster():
    go.set()
    for i in range(N):
        br.handle.mmio_write('bus', 0x20, 4, i & 0xff)


t = threading.Thread(target=poster)
t.start()
go.wait()
svc2.stop()
t.join()
svc2._run()                                 # ends at the stop mark
delta = {k: br.handle.stats[k] - before[k] for k in before}
out['race'] = [delta, svc2._pending, svc2._queue.empty(), N]
# one terminal count even if the completion hand-off raises after the
# operation was counted sent
class Peer:
    def mmio_write(self, *args):
        pass


def broken_call(*args):
    raise RuntimeError('injected hand-off failure')


svc3 = _PortService(m, 'z')
svc3.peer = Peer()
svc3._call = broken_call
svc3._started = True
br.handle._service = svc3
before = dict(br.handle.stats)
br.handle.mmio_write('bus', 0x20, 4, 1, done=lambda v, e: None)
svc3._queue.put((None, None))
svc3._run()
out['once'] = {k: br.handle.stats[k] - before[k] for k in before}
br.handle._service = None
for x in (svc, svc2, svc3):
    x.release()
del svc, svc2, svc3, x, t, q, dev, early_dev
m.close()
gc.collect()
out['br_handle'] = br.handle
out['early_handle'] = early.handle
refs['br'] = weakref.ref(br)
refs['early'] = weakref.ref(early)
del br, early, gone
gc.collect()
out['alive'] = [k for k, r in refs.items() if r() is not None]
print(json.dumps(out))
''')
    assert out['double'] == [True, True]
    assert out['still'] is True and out['first_irq'] is True
    assert out['gone_handle'] is None
    assert out['linked_after_destroy'] == ['br']
    assert out['early_built'] is False         # not committed in realize
    assert out['early_ready'] is True          # committed after the reset
    assert out['rebind'] == '/machine/gone2'
    # inside the write callback: no clock read, the virtual time stamp
    assert out['in_cb'] == [['level', 0, True, True]]
    assert out['out_cb'] == [1234]
    assert out['clock_calls'] == [False]
    pending, overflow, stats = out['bound']
    assert pending == pp.PORT_QUEUE_MAX and overflow == 5
    assert stats['queued'] == pp.PORT_QUEUE_MAX + 2
    assert stats['dropped'] == 5
    assert out['after_stop']['dropped'] == 6
    # every queued operation ends in exactly one terminal count
    # (the 2 events taken off the queue by hand above have none; the 6
    # dropped at once were never queued)
    d = out['drained']
    assert d['sent'] == d['failed'] == 0
    assert d['dropped'] - 6 == d['queued'] - 2 == pp.PORT_QUEUE_MAX
    assert out['drained_left'] == [0, True]
    delta, pending, empty, n = out['race']
    assert (pending, empty) == (0, True)
    assert delta['sent'] == delta['failed'] == 0
    # accepted ones dropped by the drain, refused ones dropped at once
    assert delta['dropped'] == n and delta['queued'] <= n
    assert out['once'] == {'queued': 1, 'sent': 1, 'dropped': 0,
                           'failed': 0}
    assert 'injected hand-off failure' in out['_stderr']
    assert out['br_handle'] is None and out['early_handle'] is None
    assert out['alive'] == [], out['alive']


@machine
def test_port_attrs_and_gate_local():
    # D72 in one local machine (fresh child):
    # - the served path: the port service's read/write handlers of three
    #   mmio "in" ports on one region, called from a thread without the
    #   BQL while the machine runs, reach the peripheral with the port's
    #   template (secure + requester_id; user + requester_id) or, without
    #   one, unspecified attributes as before;
    # - the initiator gate: a Bridge (the link window) mapped only in a
    #   view, behind pyqemu-attrs-gate devices in the system memory.  A
    #   blocked access fails (MEMTX_ERROR) or reads as zero (raz-wi)
    #   without reaching the window: its remote-write command is not
    #   queued on the "bus" port; an allowed one is forwarded and queues
    #   it.  The deny inputs, driven by a Python peripheral's IRQ
    #   output, block a world at run time and release it again; a
    #   system reset clears them in the gate's hold phase and the
    #   driver's still-high line is driven again in its exit phase
    #   (U388), so the world is denied again right after the reset;
    # - U376: the per-direction deny inputs (named "deny-secure-read",
    #   "deny-secure-write", "deny-nonsecure-read",
    #   "deny-nonsecure-write") of another gate: a non-secure write
    #   denied while non-secure reads pass (a "read non-secure, write
    #   secure only" firewall configuration), both directions, the
    #   secure ones, or-ed with the world-only input, and a reset after
    #   which the driver's still-high line denies again (U388 exit-phase
    #   re-drive; the same rules without the link,
    #   plus raz-wi with a direction denied and a migration, are
    #   test_tz_gates.py's test_gate_directions/test_gate_migration);
    # - the teardown (Device.destroy of a gate, Machine.close); the
    #   realize refusals are test_gate_refused.
    out = run_child(r'''
import json, os, signal, sys, threading
import link_build as lb
import pyqemu.link as pl
from pyqemu.board import *
from pyqemu.board import _PortService
pl.load_schema(sys.argv[2])
target = sys.argv[1]
out = {}
S, NS = Attrs(secure=True), Attrs(secure=False)
TMPL = Attrs(secure=True, requester_id=0x42)
NS_TMPL = Attrs(user=True, requester_id=7)
GW, GR, GD = lb.BASE + 0x1000, lb.BASE + 0x2000, lb.BASE + 0x3000
GP = lb.BASE + 0x5000
# rec's IRQ outputs 2..5 drive gp's per-direction inputs, 6 its
# world-only deny-nonsecure (unnamed input 1)
DIR_INPUTS = ('deny-secure-read', 'deny-secure-write',
              'deny-nonsecure-read', 'deny-nonsecure-write')


def bits(a):
    return [a.secure, a.user, a.unspecified, a.requester_id]


class Recorder(lb.IrqRegs):
    REGIONS = (MMIORegion('regs', 0x20, valid=AccessSize(4, 4),
                          impl=AccessSize(4, 4)),)
    LINK_PORTS = (LinkPort('plain', 'mmio', 'in', region='regs'),
                  LinkPort('sec', 'mmio', 'in', region=0, attrs=TMPL),
                  LinkPort('nsu', 'mmio', 'inout', region=0,
                           attrs=NS_TMPL))
    IRQ_OUTPUTS = 7

    def __init__(self):
        super().__init__()
        self.seen = []

    def reset(self, kind):
        # holds its IRQ outputs (the gate's deny lines) across a reset
        self.resets.append(kind.name)

    def read(self, region, offset, size, attrs):
        self.seen.append(['r', offset] + bits(attrs))
        return 0x5a

    def write(self, region, offset, value, size, attrs):
        self.seen.append(['w', offset, value] + bits(attrs))


rec = Recorder()
win = lb.Bridge('initiator')
st = {}


def outcome(fn, *a, **kw):
    try:
        fn(*a, **kw)
        return 'ok'
    except Exception as e:
        return type(e).__name__


def build(m):
    m.add_cpu(lb.CPU_TYPE)
    m.add_ram('sram', 0, 0x1_0000)
    m.memory.write(0, lb.TARGET)
    st['rec'] = m.add_peripheral(rec, name='rec', base=lb.BASE)
    view = m.add_view('win', base=None)
    m.add_peripheral(win, name='br', base=0, container=view)
    # secure only, bus error; non-secure only, RAZ/WI; both, deny lines
    gw = Device(lb.GATE, downstream=view, size=0x100,
                **{'allow-nonsecure': False})
    m.attach(gw, name='gw')
    gw.mmio[0].map(GW)
    gr = Device(lb.GATE, downstream=view, size=0x100,
                **{'allow-secure': False, 'raz-wi': True})
    m.attach(gr, name='gr')
    gr.mmio[0].map(GR)
    gd = Device(lb.GATE, downstream=view, size=0x100)
    m.attach(gd, name='gd')
    gd.mmio[0].map(GD)
    st['rec'].irq_out[0].connect(gd.gpio_in(0))     # deny secure
    st['rec'].irq_out[1].connect(gd.gpio_in(1))     # deny non-secure
    # U376: per-direction inputs, by name (one line each)
    gp = Device(lb.GATE, downstream=view, size=0x100)
    m.attach(gp, name='gp')
    gp.mmio[0].map(GP)
    for n, name in enumerate(DIR_INPUTS, 2):
        st['rec'].irq_out[n].connect(gp.gpio_in(0, name))
    st['rec'].irq_out[6].connect(gp.gpio_in(1))     # deny non-secure
    st['gates'] = (gw, gr, gd, gp)
    extra = Device(lb.GATE, downstream=view, size=0x10)
    m.attach(extra, name='extra')
    extra.mmio[0].map(lb.BASE + 0x4000)
    extra.destroy()


m = Machine.local(target, build)
ext = m._ext
gw, gr, gd, gp = st.pop('gates')


def rd(addr, attrs):
    try:
        return int.from_bytes(m.memory.read(addr, 4, attrs=attrs), 'little')
    except ext.MemoryAccessError as e:
        return 'err'


def wr(addr, value, attrs):
    try:
        m.memory.write(addr, value.to_bytes(4, 'little'), attrs=attrs)
        return 'ok'
    except ext.MemoryAccessError:
        return 'err'


# the window's "bus" port queues into a service that is not started
svc = _PortService(m, 'q')
win.handle._service = svc


def queued():
    items = [svc._queue.get_nowait() for _ in range(svc._pending)]
    svc._pending = 0
    return [[it[0], it[1], it[2], it[4]] for _, it in items]


def cmd(addr, attrs):
    # RADDR 0x20, RDATA 0x77, RCMD 2: a remote write on "bus"
    return [wr(addr + 0x10, 0x20, attrs), wr(addr + 0x14, 0x77, attrs),
            wr(addr + 0x18, 2, attrs)]


g = {}
g['ns_blocked'] = [cmd(GW, NS), rd(GW + 0x10, NS), win.raddr, queued(),
                   gw.props['blocked'], gw.props['forwarded']]
g['s_forwarded'] = [cmd(GW, S), rd(GW + 0x14, S), win.raddr, queued(),
                    gw.props['blocked'], gw.props['forwarded']]
g['unspec_blocked'] = [rd(GW + 0x10, None), gw.props['blocked']]
win.raddr = 0
g['raz_wi'] = [cmd(GR, S), rd(GR + 0x14, S), win.raddr, queued(),
               rd(GR + 0x10, NS), gr.props['blocked']]
# the deny inputs: rec's IRQ outputs, committed after rec's next callback
rec.handle.set_irq(0, True)
m.memory.read(lb.BASE + 0xc, 4)
g['deny_s'] = [rd(GD + 0x10, S), rd(GD + 0x10, NS), gd.props['blocked']]
# a system reset clears the gate's deny levels (the tz-ppc precedent);
# the driver's committed level stays high and the extension drives it
# again after the hold phase (U388), so the gate denies again at once
m.reset()
g['after_reset'] = [rd(GD + 0x10, S), rd(GD + 0x10, NS),
                    gd.props['blocked'],
                    ext._peripheral_irq_level(st['rec'].handle, 0)]
rec.handle.set_irq(0, False)
m.memory.read(lb.BASE + 0xc, 4)
rec.handle.set_irq(0, True)
m.memory.read(lb.BASE + 0xc, 4)
g['redriven'] = [rd(GD + 0x10, S), rd(GD + 0x10, NS), gd.props['blocked']]
rec.handle.set_irq(0, False)
rec.handle.set_irq(1, True)
m.memory.read(lb.BASE + 0xc, 4)
g['deny_ns'] = [rd(GD + 0x10, S), rd(GD + 0x10, NS), gd.props['blocked']]
rec.handle.set_irq(1, False)
m.memory.read(lb.BASE + 0xc, 4)
g['released'] = [rd(GD + 0x10, S), rd(GD + 0x10, NS), gd.props['blocked']]
out['gate'] = g


def drive(n, level):
    # rec's IRQ output n, committed after rec's next callback
    rec.handle.set_irq(n, level)
    m.memory.read(lb.BASE + 0xc, 4)


def acc(base):
    # [S read, S write, NS read, NS write] of the window's RADDR
    return ['ok' if r != 'err' else r for r in
            (rd(base + 0x10, S), wr(base + 0x10, 0x31, S),
             rd(base + 0x10, NS), wr(base + 0x10, 0x32, NS))]


d = {}
d['idle'] = acc(GP) + [gp.props['blocked']]
drive(5, True)                                  # deny-nonsecure-write
d['ns_w'] = acc(GP) + [gp.props['blocked'], win.raddr]
drive(4, True)                                  # deny-nonsecure-read
d['ns_rw'] = acc(GP) + [gp.props['blocked']]
drive(5, False)
d['ns_r'] = acc(GP) + [gp.props['blocked']]
drive(4, False)
drive(3, True)                                  # deny-secure-write
d['s_w'] = acc(GP) + [gp.props['blocked']]
drive(3, False)
drive(2, True)                                  # deny-secure-read
d['s_r'] = acc(GP) + [gp.props['blocked']]
drive(2, False)
# the world-only input or-ed with a per-direction one: releasing the
# direction leaves the world denied, releasing the world leaves it
drive(6, True)
drive(5, True)
d['or_both'] = acc(GP)
drive(5, False)
d['or_world'] = acc(GP)
drive(5, True)
drive(6, False)
d['or_dir'] = acc(GP)
# a reset clears the per-direction levels too; the driver's committed
# level stays high and is driven again after the hold phase (U388)
m.reset()
d['after_reset'] = acc(GP) + [
    ext._peripheral_irq_level(st['rec'].handle, 5)]
drive(5, False)
drive(5, True)
d['redriven'] = acc(GP)
drive(5, False)
d['released'] = acc(GP) + [gp.props['blocked'], gp.props['forwarded']]
out['dir'] = d
win.handle._service = None
svc.release()
rec.seen.clear()

# the served path, from a thread without the BQL while the machine runs
served = _PortService(m, 'x')
ports = {p.name: p for p in served.ports}


def work():
    try:
        ports['rec.sec'].write(0x4, 4, 0x11)
        ports['rec.sec'].read(0x8, 4)
        ports['rec.nsu'].write(0x4, 4, 0x22)
        ports['rec.plain'].read(0x8, 4)
    except BaseException as e:
        out['thread_error'] = repr(e)
    finally:
        os.kill(os.getpid(), signal.SIGTERM)


t = threading.Thread(target=work)
t.start()
m.run()
t.join()
out['served'] = list(rec.seen)
served.release()
del gw, gr, gd, gp, ports, served
m.close()
print(json.dumps(out))
''')
    assert 'thread_error' not in out, out['thread_error']
    g = out['gate']
    # blocked: a bus error each, nothing reached the window, nothing
    # queued on its link port
    assert g['ns_blocked'] == [['err'] * 3, 'err', 0, [], 4, 0], g
    # allowed: forwarded to the window, which queued the remote write
    assert g['s_forwarded'] == [['ok'] * 3, 0x77, 0x20,
                                [['write', 'bus', 0x20, 0x77]], 4, 4], g
    # MEMTXATTRS_UNSPECIFIED is non-secure
    assert g['unspec_blocked'] == ['err', 5], g
    # raz-wi: writes ignored, reads zero, nothing forwarded or queued
    assert g['raz_wi'] == [['ok'] * 3, 0, 0, [], 0, 4], g
    assert g['deny_s'] == ['err', 0, 1], g
    # reset cleared deny-secure; the driver still holds its line high,
    # and the extension drove it again after the hold phase (U388)
    assert g['after_reset'] == ['err', 0, 2, True], g
    assert g['redriven'] == ['err', 0, 3], g
    assert g['deny_ns'] == [0, 'err', 4], g
    assert g['released'] == [0, 0, 4], g
    d = out['dir']
    ok, err = 'ok', 'err'
    assert d['idle'] == [ok, ok, ok, ok, 0], d
    # non-secure reads pass, the non-secure write never reaches the
    # window (RADDR keeps the secure write's value)
    assert d['ns_w'] == [ok, ok, ok, err, 1, 0x31], d
    assert d['ns_rw'] == [ok, ok, err, err, 3], d
    assert d['ns_r'] == [ok, ok, err, ok, 4], d
    assert d['s_w'] == [ok, err, ok, ok, 5], d
    assert d['s_r'] == [err, ok, ok, ok, 6], d
    assert d['or_both'] == [ok, ok, err, err], d
    assert d['or_world'] == [ok, ok, err, err], d
    assert d['or_dir'] == [ok, ok, ok, err], d
    assert d['after_reset'] == [ok, ok, ok, err, True], d
    assert d['redriven'] == [ok, ok, ok, err], d
    assert d['released'] == [ok, ok, ok, ok, 13, 35], d
    # the port's template reaches the callbacks; no template: unspecified
    # ([secure, user, unspecified, requester_id])
    assert out['served'] == [
        ['w', 4, 0x11, True, False, False, 0x42],
        ['r', 8, True, False, False, 0x42],
        ['w', 4, 0x22, False, True, False, 7],
        ['r', 8, False, False, True, 0]], out['served']


@machine
def test_gate_refused():
    # D72: a pyqemu-attrs-gate without its downstream link, or with size
    # 0, fails its realize: a construction failure (D26), one fresh child
    # each
    for props, why in (("size=0x100", 'downstream link is not set'),
                       ("downstream=v, size=0", 'size must be non-zero')):
        out = run_child(r'''
import json, sys
import link_build as lb
from pyqemu.board import *
out = {}


def build(m):
    m.add_cpu(lb.CPU_TYPE)
    v = m.add_view('v', base=None)
    m.attach(Device(lb.GATE, %s))


try:
    Machine.local(sys.argv[1], build)
    out['error'] = None
except Exception as e:  # the extension's ConstructionError
    out['error'] = f'{type(e).__name__}: {e}'
print(json.dumps(out))
''' % props)
        assert out['error'].startswith('ConstructionError') and \
            why in out['error'], (props, out)


# --- Without pytest (the meson suite) --------------------------------------

def main():
    global PKGDIR, GENDIR, MODULE  # pylint: disable=global-statement
    parser = argparse.ArgumentParser()
    parser.add_argument('--pkgdir', default=PKGDIR)
    parser.add_argument('--gendir', default=GENDIR)
    parser.add_argument('--module', default=MODULE)
    parser.add_argument('-k', dest='only', default=None)
    args = parser.parse_args()
    PKGDIR, GENDIR, MODULE = args.pkgdir, args.gendir, args.module
    reason = _machine_reason()
    tests = [(name, fn) for name, fn in sorted(globals().items())
             if name.startswith('test_') and callable(fn) and
             (args.only is None or args.only in name)]
    failed = skipped = 0
    for name, fn in tests:
        if getattr(fn, 'machine', False) and reason:
            skipped += 1
            print(f'SKIP {name}: {reason}')
            continue
        t0 = time.monotonic()
        try:
            fn()
            print(f'PASS {name} ({time.monotonic() - t0:.1f} s)')
        except Exception:  # pylint: disable=broad-except
            failed += 1
            print(f'FAIL {name}')
            traceback.print_exc()
        sys.stdout.flush()
    if failed:
        return 1
    return 77 if skipped else 0


if __name__ == '__main__':
    sys.exit(main())
