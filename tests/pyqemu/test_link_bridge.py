#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# The first foreign-simulator bridge (pyqemu U39, D6 R2).
#
# pyqemu.link.bridge.SimBridge is a layer-3 adapter: it maps a
# simulator's ports onto the link through a PeerLink(kind='foreign')
# (the user's choice for an in-process Python adapter).  Here it fronts
# StubSim, a deterministic stand-in for a
# simavr or Verilator model (a register file, a RAM, an interrupt line,
# GPIO in and out), and attaches to a real pyqemu.link.Coordinator as a
# PEER_FOREIGN peer.  A Python PeerLink "cpu" drives it through the
# coordinator: register and memory accesses, an interrupt raised by a
# register write, a GPIO input edge that raises the interrupt and GPIO
# output edges.  A tap on the bridge's transport records every frame it
# exchanged, decoded by the tap's own framing code, and the test checks
# the recorded exchange.  Further cases drive the bridge from a raw
# hand-written coordinator (error codes, drops, seq rules, framing
# fault, refusals, WELCOME checks, heartbeat), check that a long
# simulator call does not stop the heartbeat and that edges keep the
# simulator's order under concurrent calls, tear it down from either
# side, and run it in a child process over a passed socketpair fd.  No
# QEMU and no external simulator are involved.
#
# Usage: test_link_bridge.py [--gendir <build>] [--protoc <protoc>]
#        [unittest args]
# Needs the Python protobuf runtime and qemu.qmp, as test_link.py; exits
# 77 (skip) when they or the generated module and protoc are missing.

"""The foreign-simulator bridge through the coordinator (pyqemu U39)."""

import argparse
import ast
import atexit
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest

sys.dont_write_bytecode = True
SRCDIR = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.realpath(__file__))))
sys.path[:0] = [SRCDIR, os.path.join(SRCDIR, 'python')]

SKIP = 77
WAIT = 5.0

# pylint: disable=invalid-name,missing-function-docstring
link = wire = bridge = pb = None
GENDIR = None


def setup(gendir, protoc):
    """Import pyqemu.link and load the schema; return a skip reason (as
    test_link.py: only the optional prerequisites skip)."""
    # pylint: disable=import-outside-toplevel
    global link, wire, bridge, pb, GENDIR  # pylint: disable=global-statement
    try:
        import google.protobuf
    except ImportError as exc:
        return f'no protobuf runtime: {exc}'
    try:
        import qemu.qmp  # noqa: F401  pylint: disable=unused-import
    except ImportError as exc:
        return f'no qemu.qmp for the pyqemu package: {exc}'
    import pyqemu.link as link_mod
    from pyqemu.link import bridge as bridge_mod
    from pyqemu.link import wire as wire_mod
    if gendir is None:
        protoc = protoc or shutil.which('protoc')
        if protoc is None:
            return 'no --gendir and no protoc'
        gendir = tempfile.mkdtemp(prefix='pyqemu-u39-gen-')
        atexit.register(shutil.rmtree, gendir)
        subprocess.run([protoc, '-I', SRCDIR, f'--python_out={gendir}',
                        os.path.join(SRCDIR, 'pyqemu', 'link',
                                     'link.proto')], check=True)
    link, wire, bridge = link_mod, wire_mod, bridge_mod
    pb = link.load_schema(gendir)
    GENDIR = gendir
    print(f'schema: {pb.__file__}, protobuf {google.protobuf.__version__}',
          file=sys.stderr)
    return None


def wait_for(predicate, timeout=WAIT):
    end = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > end:
            return False
        time.sleep(0.002)
    return True


def link_threads():
    return [t for t in threading.enumerate()
            if t.name.startswith('link-') and t.is_alive()]


# -- the stub simulator ------------------------------------------------------

def make_stub():
    """StubSim, defined once the bridge module is imported."""

    class StubSim(bridge.Simulator):
        """
        A deterministic simulator: 32-bit registers on ``regs``, 4 KiB
        of RAM on ``ram``, one interrupt line ``irq``, four GPIO inputs
        ``gpio_in`` and four outputs ``gpio_out``.  Virtual time starts
        at 1000 ns and advances 10 ns after each served access (and by
        `advance`); nothing else moves it.
        """
        ID, CTRL, STATUS, DOORBELL = 0x00, 0x04, 0x08, 0x0c
        GPIO_OUT, GPIO_IN, SCRATCH, RAISE = 0x10, 0x14, 0x18, 0x7c
        GPIO_TOGGLE, CLOSED, CODE77 = 0x20, 0x70, 0x74
        ID_VALUE = 0x53545542            # "STUB"
        ACCESS_NS = 10
        RAM = 4096
        PORTS = None

        def __init__(self):
            self.t = 1000
            self.regs = {self.CTRL: 0, self.STATUS: 0, self.GPIO_OUT: 0,
                         self.GPIO_IN: 0, self.SCRATCH: 0}
            self.ram = bytearray(self.RAM)
            self.irq = False
            self.log = []
            self.edges = []     # every edge emitted, in order
            self.emit = None
            self.fail_now = False   # the next now() raises once

        @staticmethod
        def ports():
            P = bridge.SimPort
            return [P('regs', 'mmio', 'in'), P('ram', 'mem', 'in'),
                    P('irq', 'irq', 'out', 1),
                    P('gpio_in', 'gpio', 'in', 4),
                    P('gpio_out', 'gpio', 'out', 4)]

        def bind(self, emit):
            def recorded(port, line, level):
                emit(port, line, level)
                self.edges.append((port, line, level, self.t))
            self.emit = recorded

        def now(self):
            if self.fail_now:
                self.fail_now = False
                raise RuntimeError('clock read failed')
            return self.t

        def advance(self, ns):
            self.t += ns

        def toggle(self, mask):
            """Flip GPIO_OUT bits (the simulator's own activity)."""
            old = self.regs[self.GPIO_OUT]
            new = old ^ (mask & 0xf)
            self.regs[self.GPIO_OUT] = new
            for line in range(4):
                if (old ^ new) >> line & 1:
                    self.emit('gpio_out', line, bool(new >> line & 1))
            self.t += 1

        def stall(self, seconds):
            """A long simulator step."""
            time.sleep(seconds)
            self.t += 1000

        def _update_irq(self):
            level = bool(self.regs[self.STATUS] & self.regs[self.CTRL] & 3)
            if level != self.irq:
                self.irq = level
                self.emit('irq', 0, level)

        def _check(self, addr, size):
            if size != 4 or addr % 4 or \
               addr not in self.regs and addr not in (
                   self.ID, self.DOORBELL, self.RAISE, self.GPIO_TOGGLE,
                   self.CLOSED, self.CODE77):
                raise link.BusError(f'no register {addr:#x}/{size}')

        def mmio_read(self, port, addr, size):
            self._check(addr, size)
            if addr == self.RAISE:
                raise RuntimeError('model bug')
            if addr == self.CLOSED:
                raise link.LinkDown('a nested session went down')
            if addr == self.CODE77:
                raise link.RemoteError('a later minor', code='ERR_77')
            value = self.ID_VALUE if addr == self.ID else \
                self.regs.get(addr, 0)
            self.log.append(('read', addr, value, self.t))
            self.t += self.ACCESS_NS
            return value

        def mmio_write(self, port, addr, size, value):
            self._check(addr, size)
            if addr in (self.ID, self.GPIO_IN):
                raise link.BusError(f'register {addr:#x} is read-only')
            self.log.append(('write', addr, value, self.t))
            if addr == self.DOORBELL:
                self.regs[self.STATUS] |= 1
            elif addr == self.STATUS:
                self.regs[self.STATUS] &= ~value
            elif addr == self.GPIO_TOGGLE:
                old = self.regs[self.GPIO_OUT]
                self.regs[self.GPIO_OUT] = old ^ (value & 0xf)
                for line in range(4):
                    if value >> line & 1:
                        self.emit('gpio_out', line, not old >> line & 1)
            elif addr == self.GPIO_OUT:
                old, new = self.regs[addr], value & 0xf
                self.regs[addr] = new
                for line in range(4):
                    if (old ^ new) >> line & 1:
                        self.emit('gpio_out', line, bool(new >> line & 1))
            else:
                self.regs[addr] = value
            self._update_irq()
            self.t += self.ACCESS_NS

        def mem_read(self, port, addr, length):
            if addr + length > self.RAM:
                raise link.BusError('outside RAM')
            self.log.append(('load', addr, length, self.t))
            self.t += self.ACCESS_NS
            return self.ram[addr:addr + length]

        def mem_write(self, port, addr, data):
            if addr + len(data) > self.RAM:
                raise link.BusError('outside RAM')
            self.log.append(('store', addr, len(data), self.t))
            self.ram[addr:addr + len(data)] = data
            self.t += self.ACCESS_NS

        def line_in(self, port, line, level):
            self.log.append(('line', line, level, self.t))
            old = self.regs[self.GPIO_IN]
            new = old | 1 << line if level else old & ~(1 << line)
            self.regs[self.GPIO_IN] = new
            if new & ~old:
                self.regs[self.STATUS] |= 2
            self._update_irq()

    return StubSim


# -- the tap -----------------------------------------------------------------

class Tap:
    """
    A transport wrapper that records the frames on it, in the order the
    bridge wrote (``tx``) or read (``rx``) them.  It parses the bytes
    with its own framing code, not with wire.decode.
    """

    def __init__(self, inner):
        self.inner = inner
        self.private = inner.private
        self.kind = inner.kind
        self.identity = None
        self.frames = []        # (n, 'tx'|'rx', Envelope, payload)
        self._rx = bytearray()
        self._lock = threading.Lock()

    @staticmethod
    def _parse(buf):
        out = []
        while len(buf) >= 4:
            (flen,) = struct.unpack_from('<I', buf)
            if len(buf) < 4 + flen:
                break
            (hlen,) = struct.unpack_from('<H', buf, 4)
            env = pb.Envelope()
            env.ParseFromString(bytes(buf[6:6 + hlen]))
            out.append((env, bytes(buf[6 + hlen:4 + flen])))
            del buf[:4 + flen]
        return out

    def _log(self, way, frames):
        with self._lock:
            for env, payload in frames:
                self.frames.append((len(self.frames), way, env, payload))

    def send(self, data):
        buf = bytearray(data)
        frames = self._parse(buf)
        assert not buf, 'a partial frame was sent'
        # logged before the write: the other end may answer (and the
        # test look) as soon as the bytes are out.  The bridge's sends
        # are serialized, so the log keeps their order.
        self._log('tx', frames)
        self.inner.send(data)

    def read(self, n):
        data = self.inner.read(n)
        self._rx += data
        self._log('rx', self._parse(self._rx))
        return data

    def close(self):
        self.inner.close()

    def transcript(self, names, keep_heartbeat=False):
        """One line per frame: direction, type, port name, body."""
        out = []
        with self._lock:
            frames = list(self.frames)
        for _, way, env, payload in frames:
            typ = pb.MsgType.Name(env.type)[4:]
            if not keep_heartbeat and typ in ('PING', 'PONG', 'CLOCK'):
                continue
            arm = env.WhichOneof('body')
            body = getattr(env, arm) if arm else None
            fields = []
            if typ in ('MMIO_READ_REQ', 'MMIO_WRITE_REQ', 'MEM_READ_REQ',
                       'MEM_WRITE_REQ'):
                fields.append(f'addr={body.addr:#x}')
                if typ.startswith('MMIO'):
                    fields.append(f'size={body.size}')
                if typ == 'MMIO_WRITE_REQ':
                    fields.append(f'value={body.value:#x}')
                if typ == 'MEM_READ_REQ':
                    fields.append(f'len={body.len}')
            elif typ == 'MMIO_READ_RSP':
                fields.append(f'value={body.value:#x}')
            elif typ in ('IRQ', 'GPIO_LEVEL'):
                fields.append(f'line={body.line} level={int(body.level)}')
            elif typ == 'ERROR':
                fields.append(pb.ErrorCode.Name(body.code))
            if payload:
                fields.append(f'payload={len(payload)}')
            if typ in ('IRQ', 'GPIO_LEVEL') or typ.endswith('RSP'):
                fields.append(f'@{env.vtime_ns}')
            port = names.get(env.port, '') if env.port else ''
            out.append(' '.join([way, typ] + ([port] if port else []) +
                                fields))
        return out


# -- the initiator peer ------------------------------------------------------

class Cpu:
    """The PeerLink side: a bus, a DMA master, an IRQ input, GPIO out
    to the simulator's inputs and GPIO in from its outputs."""

    def __init__(self):
        self.irq = []
        self.gpio = []
        self.got = threading.Condition()

    def on_irq(self, line, level, vtime_ns):
        with self.got:
            self.irq.append((line, level, vtime_ns))
            self.got.notify_all()

    def on_gpio(self, line, level, vtime_ns):
        with self.got:
            self.gpio.append((line, level, vtime_ns))
            self.got.notify_all()

    def ports(self):
        P = link.Port
        return [P('bus', 'mmio', 'out'), P('dma', 'mem', 'out'),
                P('irq_in', 'irq', 'in', 1, event=self.on_irq),
                P('gpio_ctl', 'gpio', 'out', 4),
                P('gpio_mon', 'gpio', 'in', 4, event=self.on_gpio)]

    def wait(self, what, count):
        with self.got:
            return self.got.wait_for(lambda: len(what) >= count, WAIT)


def compose(coord, sim='sim'):
    coord.connect('cpu', 'bus', sim, 'regs')
    coord.connect('cpu', 'dma', sim, 'ram')
    coord.connect(sim, 'irq', 'cpu', 'irq_in')
    coord.connect('cpu', 'gpio_ctl', sim, 'gpio_in')
    coord.connect(sim, 'gpio_out', 'cpu', 'gpio_mon')


EXPECTED = [
    # a response carries the simulator time at which the request was
    # served (PeerLink stamps it before the handler runs); an edge the
    # time it was emitted
    'tx HELLO', 'tx PORTS', 'rx WELCOME',
    'rx MMIO_READ_REQ regs addr=0x0 size=4',
    'tx MMIO_READ_RSP regs value=0x53545542 @1000',
    'rx MMIO_WRITE_REQ regs addr=0x18 size=4 value=0x12345678',
    'tx MMIO_WRITE_RSP regs @1010',
    'rx MMIO_READ_REQ regs addr=0x18 size=4',
    'tx MMIO_READ_RSP regs value=0x12345678 @1020',
    'rx MEM_WRITE_REQ ram addr=0x100 payload=64',
    'tx MEM_WRITE_RSP ram @1030',
    'rx MEM_READ_REQ ram addr=0x100 len=64',
    'tx MEM_READ_RSP ram payload=64 @1040',
    'rx MMIO_WRITE_REQ regs addr=0x4 size=4 value=0x3',
    'tx MMIO_WRITE_RSP regs @1050',
    # the interrupt the doorbell write raises leaves before the RSP
    'rx MMIO_WRITE_REQ regs addr=0xc size=4 value=0x1',
    'tx IRQ irq line=0 level=1 @1060',
    'tx MMIO_WRITE_RSP regs @1060',
    'rx MMIO_WRITE_REQ regs addr=0x8 size=4 value=0x1',
    'tx IRQ irq line=0 level=0 @1070',
    'tx MMIO_WRITE_RSP regs @1070',
    # a GPIO input edge raises the interrupt
    'rx GPIO_LEVEL gpio_in line=2 level=1 @500',
    'tx IRQ irq line=0 level=1 @1080',
    'rx MMIO_READ_REQ regs addr=0x14 size=4',
    'tx MMIO_READ_RSP regs value=0x4 @1080',
    'rx MMIO_WRITE_REQ regs addr=0x8 size=4 value=0x2',
    'tx IRQ irq line=0 level=0 @1090',
    'tx MMIO_WRITE_RSP regs @1090',
    'rx MMIO_WRITE_REQ regs addr=0x10 size=4 value=0x5',
    'tx GPIO_LEVEL gpio_out line=0 level=1 @1100',
    'tx GPIO_LEVEL gpio_out line=2 level=1 @1100',
    'tx MMIO_WRITE_RSP regs @1100',
    # bus errors of the simulator travel as ERR_BUS_ERROR
    'rx MMIO_READ_REQ regs addr=0x40 size=4',
    'tx ERROR regs ERR_BUS_ERROR',
    'rx MMIO_READ_REQ regs addr=0x0 size=2',
    'tx ERROR regs ERR_BUS_ERROR',
    'rx MEM_READ_REQ ram addr=0xff0 len=32',
    'tx ERROR ram ERR_BUS_ERROR',
    'rx MMIO_READ_REQ regs addr=0x7c size=4',
    'tx ERROR regs ERR_INTERNAL',
]


class BridgeThroughCoordinator(unittest.TestCase):
    """The bridge as a PEER_FOREIGN peer of a real coordinator."""

    # heartbeats: 100 ms at the bridge, so its CLOCK shows up soon
    COORD_KW = {}
    BRIDGE_KW = {'heartbeat_ms': 100}
    CPU_KW = {}

    def setUp(self):
        self.downs = []
        self.resets = []
        self.br = self.cpu = None
        self.coord = link.Coordinator(
            default_deadline_ms=2000,
            on_down=lambda peer, why: self.downs.append((peer, why)),
            on_reset=lambda peer, why: self.resets.append((peer, why)),
            **self.COORD_KW)
        compose(self.coord)
        self.sim = make_stub()()
        c_end, b_end = link.socketpair()
        self.coord.attach(c_end)
        self.tap = Tap(b_end)
        self.br = bridge.SimBridge(self.tap, 'sim', self.sim,
                                   self.sim.ports(), **self.BRIDGE_KW)
        self.br.start(WAIT)
        self.stub = Cpu()
        c_end, p_end = link.socketpair()
        self.coord.attach(c_end)
        self.cpu = link.PeerLink(p_end, 'cpu', self.stub.ports(),
                                 clock=lambda: 500, **self.CPU_KW)
        self.cpu.start(WAIT)

    def tearDown(self):
        self.coord.close()
        for end in (self.cpu, self.br):
            if end is not None:
                end.close()
        self.assertTrue(wait_for(lambda: not link_threads()),
                        f'threads left: {link_threads()}')

    def names(self):
        return {pid: name for name, pid in self.br.bound.items()}

    def test_demo_exchange(self):
        sim, cpu, stub = self.sim, self.cpu, self.stub
        sess = self.coord.wait_peer('sim')
        self.assertEqual(sess.peer_kind, 'PEER_FOREIGN')
        self.assertEqual(self.br.caps, bridge.BRIDGE_CAPS)
        self.assertEqual(sorted(self.br.bound),
                         ['gpio_in', 'gpio_out', 'irq', 'ram', 'regs'])
        # register and memory accesses
        self.assertEqual(cpu.mmio_read('bus', sim.ID, 4), sim.ID_VALUE)
        cpu.mmio_write('bus', sim.SCRATCH, 4, 0x12345678)
        self.assertEqual(cpu.mmio_read('bus', sim.SCRATCH, 4), 0x12345678)
        data = b'link' * 16
        cpu.mem_write('dma', 0x100, data)
        self.assertEqual(bytes(sim.ram[0x100:0x140]), data)
        self.assertEqual(cpu.mem_read('dma', 0x100, 64), data)
        # an interrupt raised by a register write: on the cpu side
        # before the write returns (the bridge sends it first and the
        # coordinator keeps the order)
        cpu.mmio_write('bus', sim.CTRL, 4, 3)
        cpu.mmio_write('bus', sim.DOORBELL, 4, 1)
        self.assertEqual(stub.irq, [(0, True, 1060)])
        cpu.mmio_write('bus', sim.STATUS, 4, 1)
        self.assertEqual(stub.irq[1:], [(0, False, 1070)])
        # a GPIO edge into the simulator
        cpu.set_level('gpio_ctl', 2, True)
        self.assertTrue(stub.wait(stub.irq, 3))
        self.assertEqual(stub.irq[2], (0, True, 1080))
        self.assertEqual(cpu.mmio_read('bus', sim.GPIO_IN, 4), 0x4)
        cpu.mmio_write('bus', sim.STATUS, 4, 2)
        self.assertEqual(stub.irq[3], (0, False, 1090))
        # GPIO output edges out of it
        cpu.mmio_write('bus', sim.GPIO_OUT, 4, 0x5)
        self.assertEqual(stub.gpio, [(0, True, 1100), (2, True, 1100)])
        # failures
        for fn in (lambda: cpu.mmio_read('bus', 0x40, 4),
                   lambda: cpu.mmio_read('bus', sim.ID, 2),
                   lambda: cpu.mem_read('dma', 0xff0, 32)):
            with self.assertRaises(link.BusError):
                fn()
        with self.assertRaises(link.InternalError):
            cpu.mmio_read('bus', sim.RAISE, 4)
        self.assertFalse(self.br.is_down)
        got = self.tap.transcript(self.names())
        print('\n'.join(['recorded exchange (bridge side):'] + got),
              file=sys.stderr)
        self.assertEqual(got, EXPECTED)
        # every frame in each direction is numbered 1, 2, ...
        for way in ('tx', 'rx'):
            seqs = [env.seq for _, w, env, _ in self.tap.frames if w == way]
            self.assertEqual(seqs, list(range(1, len(seqs) + 1)))
        # the GPIO event was stamped 500 by the cpu and applied at 1080:
        # the bridge's next heartbeat CLOCK reports it late by 580 ns
        def clocks():
            return [(env.clock.events_late, env.clock.max_lateness_ns)
                    for _, w, env, _ in list(self.tap.frames)
                    if w == 'tx' and env.type == pb.MSG_CLOCK]
        self.assertTrue(wait_for(lambda: (1, 580) in clocks()), clocks())
        self.assertEqual(sim.log[-1], ('write', sim.GPIO_OUT, 5, 1100))

    def test_heartbeat_clock_through_coordinator(self):
        br = self.br
        self.assertTrue(wait_for(lambda: br.link.stats['ping'] >= 1 and
                                 br.link.stats['pong'] >= 1, 3))
        sess = self.coord.wait_peer('sim')
        self.assertTrue(wait_for(lambda: sess.stats['clock'] >= 1, 3))
        clocks = [env for _, w, env, _ in self.tap.frames
                  if w == 'tx' and env.type == pb.MSG_CLOCK]
        self.assertTrue(clocks)

    def test_drive_emits(self):
        sim = self.sim
        self.cpu.mmio_write('bus', sim.CTRL, 4, 1)

        def ring():
            sim.advance(1000)
            sim.regs[sim.STATUS] |= 1
            sim._update_irq()   # pylint: disable=protected-access
        self.br.drive(ring)
        self.assertTrue(self.stub.wait(self.stub.irq, 1))
        self.assertEqual(self.stub.irq, [(0, True, 2010)])
        with self.assertRaises(ValueError):
            self.br.drive(sim.emit, 'gpio_in', 0, True)   # an input
        with self.assertRaises(ValueError):
            self.br.drive(sim.emit, 'irq', 1, True)       # no line 1

    def test_bye_from_bridge(self):
        self.br.bye('simulator stops')
        self.assertTrue(wait_for(lambda: self.downs, WAIT))
        self.assertEqual(self.downs[0][0], 'sim')
        self.assertIn('simulator stops', self.downs[0][1])
        with self.assertRaises(link.ClosedError):
            self.cpu.mmio_read('bus', 0, 4)
        self.assertFalse(self.cpu.is_down)
        self.assertEqual(self.tap.transcript({})[-1], 'tx BYE')

    def test_coordinator_closes(self):
        self.coord.close('end of run')
        self.assertTrue(self.br.wait_down(WAIT))
        self.assertEqual(self.br.down_reason, 'bye received: end of run')
        # an edge after DOWN is not sent, and is counted
        self.br.drive(self.sim.emit, 'irq', 0, True)
        self.assertEqual(self.br.stats['unsent'], 1)

    def test_now_fails_after_call(self):
        # a failing now() after the call neither replaces the call's
        # exception nor keeps its edges back; the cached time stays
        sim = self.sim

        def step():
            sim.emit('irq', 0, True)
            sim.fail_now = True
            raise ValueError('step failed')
        with self.assertRaisesRegex(ValueError, 'step failed'):
            self.br.drive(step)
        self.assertEqual(self.br.stats['emitted'], 1)
        self.assertTrue(self.stub.wait(self.stub.irq, 1))
        self.assertEqual(self.stub.irq, [(0, True, 1000)])
        self.assertEqual(self.br.link.clock(), 1000)

    def test_error_mapping(self):
        # as PeerLink: a LinkDown from the simulator is ERR_CLOSED, a code
        # outside v1 keeps its number through the coordinator
        sim = self.sim
        with self.assertRaises(link.ClosedError):
            self.cpu.mmio_read('bus', sim.CLOSED, 4)
        with self.assertRaises(link.RemoteError) as ctx:
            self.cpu.mmio_read('bus', sim.CODE77, 4)
        self.assertEqual(ctx.exception.code, 'ERR_77')
        self.assertFalse(self.br.is_down)

    def test_notify_reset(self):
        self.br.notify_reset('simulator reset')
        self.assertTrue(wait_for(lambda: self.resets))
        self.assertEqual(self.resets, [('sim', 'simulator reset')])
        self.assertIn('tx RESET', self.tap.transcript({}))

    def test_concurrent_edge_order(self):
        """Edges of drive() on one thread and of served writes on the
        reader thread leave in simulator order; a served write's edge
        leaves before its RSP."""
        sim, stub, n_drive, n_write = self.sim, self.stub, 300, 100

        def driver():
            for _ in range(n_drive):
                self.br.drive(sim.toggle, 0b0001)
        thread = threading.Thread(target=driver)
        thread.start()
        for _ in range(n_write):
            self.cpu.mmio_write('bus', sim.GPIO_TOGGLE, 4, 0b0010)
        thread.join(WAIT * 4)
        total = n_drive + n_write
        self.assertEqual(len(sim.edges), total)
        self.assertTrue(stub.wait(stub.gpio, total))
        frames = list(self.tap.frames)
        wire_edges = [(env.gpio_level.line, env.gpio_level.level,
                       env.vtime_ns) for _, w, env, _ in frames
                      if w == 'tx' and env.type == pb.MSG_GPIO_LEVEL]
        sim_edges = [(line, level, t) for _, line, level, t in sim.edges]
        self.assertEqual(wire_edges, sim_edges)
        self.assertEqual(stub.gpio, sim_edges)
        stamps = [t for _, _, t in wire_edges]
        self.assertEqual(stamps, sorted(stamps))
        for line in (0, 1):
            levels = [lv for ln, lv, _ in wire_edges if ln == line]
            self.assertEqual(levels, [i % 2 == 0 for i in range(len(levels))])
            self.assertEqual(levels[-1], bool(sim.regs[sim.GPIO_OUT] >> line
                                              & 1))
        # the k-th line-1 edge lies between the k-th toggle request and
        # its RSP
        reqs = edges = rsps = 0
        for _, way, env, _ in frames:
            if way == 'rx' and env.type == pb.MSG_MMIO_WRITE_REQ:
                reqs += 1
            elif way == 'tx' and env.type == pb.MSG_GPIO_LEVEL and \
                    env.gpio_level.line == 1:
                edges += 1
                self.assertLessEqual(edges, reqs)
            elif way == 'tx' and env.type == pb.MSG_MMIO_WRITE_RSP:
                rsps += 1
                self.assertGreaterEqual(edges, rsps)
        self.assertEqual((reqs, edges, rsps), (n_write,) * 3)

    def test_duplicate_peer_refused(self):
        c_end, b_end = link.socketpair()
        self.coord.attach(c_end)
        other = bridge.SimBridge(b_end, 'sim', make_stub()(),
                                 self.sim.ports())
        with self.assertRaises(link.Refused) as ctx:
            other.start(WAIT)
        self.assertEqual(ctx.exception.code, 'ERR_BUSY')
        other.close()


class LongSimulatorCall(BridgeThroughCoordinator):
    """A simulator call longer than every heartbeat window does not
    take the bridge DOWN: its PINGs and PONGs are stamped from the
    cached time and never wait for the simulator lock."""

    COORD_KW = {'heartbeat_ms': 50, 'heartbeat_misses': 3}
    BRIDGE_KW = {'heartbeat_ms': 50, 'heartbeat_misses': 3}
    CPU_KW = {'heartbeat_ms': 50, 'heartbeat_misses': 3}
    STALL = 0.6         # four times the 150 ms windows

    def test_long_drive(self):
        sim, br = self.sim, self.br
        self.cpu.mmio_write('bus', sim.SCRATCH, 4, 0x5a)
        pings = br.link.stats['ping']
        out = {}
        thread = threading.Thread(target=lambda: out.setdefault(
            'r', br.drive(sim.stall, self.STALL)))
        thread.start()
        time.sleep(0.05)
        # a request served during the stall waits for the lock
        start = time.monotonic()
        self.assertEqual(self.cpu.mmio_read('bus', sim.SCRATCH, 4), 0x5a)
        self.assertGreater(time.monotonic() - start, self.STALL / 2)
        thread.join(WAIT)
        self.assertFalse(br.is_down, br.down_reason)
        self.assertFalse(self.cpu.is_down, self.cpu.down_reason)
        self.assertEqual(self.downs, [])
        self.assertGreaterEqual(br.link.stats['ping'] - pings, 4)
        self.assertEqual(self.coord.wait_peer('sim').session_id,
                         br.link.session_id)

    # the scenario cases run with the default heartbeats only
    test_demo_exchange = test_heartbeat_clock_through_coordinator = None
    test_drive_emits = test_bye_from_bridge = None
    test_coordinator_closes = test_duplicate_peer_refused = None
    test_error_mapping = test_notify_reset = None
    test_concurrent_edge_order = test_now_fails_after_call = None


class RawCoordinator:
    """A hand-driven coordinator end over a raw socket."""

    def __init__(self, sock):
        self.sock = sock
        self.seq = 0
        sock.settimeout(WAIT)

    def send(self, env, payload=b'', seq=None):
        if seq is None:
            self.seq += 1
            seq = self.seq
        env.seq = seq
        self.sock.sendall(wire.encode(env, payload))

    def recv(self):
        return wire.decode(pb, lambda n: self.sock.recv(n, socket.MSG_WAITALL))

    def recv_skip(self):
        """The next frame that is not a heartbeat."""
        while True:
            env, payload = self.recv()
            if env.type not in (pb.MSG_PING, pb.MSG_CLOCK):
                return env, payload


class BridgeAgainstRawCoordinator(unittest.TestCase):
    """The bridge's session on the wire, frame by frame (PeerLink's
    rules, seen from a hand-written coordinator)."""

    def setUp(self):
        self.sim = make_stub()()
        a, b = socket.socketpair()
        self.raw = RawCoordinator(a)
        self.br = bridge.SimBridge(link.SocketTransport(b, private=True),
                                   'sim', self.sim, self.sim.ports(),
                                   heartbeat_ms=0)

    def tearDown(self):
        self.br.close()
        self.raw.sock.close()
        self.assertTrue(wait_for(lambda: not link_threads()),
                        f'threads left: {link_threads()}')

    def start(self, welcome=None, **kw):
        """Run the handshake in a thread; return the exception or None."""
        out = {}

        def run():
            try:
                self.br.start(WAIT)
            except Exception as exc:  # pylint: disable=broad-except
                out['exc'] = exc
        thread = threading.Thread(target=run)
        thread.start()
        hello, _ = self.raw.recv()
        ports, _ = self.raw.recv()
        self.assertEqual(hello.hello.peer_kind, pb.PEER_FOREIGN)
        self.assertEqual({c.name for c in hello.hello.caps},
                         set(bridge.BRIDGE_CAPS))
        self.decls = {d.name: d for d in ports.ports.decls}
        if welcome is None:
            welcome = wire.make(pb, 'MSG_WELCOME')
            welcome.welcome.major = kw.get('major', 1)
            wire.add_caps(welcome.welcome.caps,
                          kw.get('caps', bridge.BRIDGE_CAPS))
            names = kw.get('names', sorted(self.decls))
            for i, name in enumerate(names, 1):
                kind = self.decls[name].kind if name in self.decls \
                    else pb.PORT_MMIO
                welcome.welcome.ports.add(name=name, kind=kind, id=i)
            self.ids = {name: i for i, name in enumerate(names, 1)}
        self.raw.send(welcome)
        thread.join(WAIT)
        return out.get('exc')

    def req(self, name, port, corr, payload=b'', **fields):
        env = wire.make(pb, name, port=port, corr_id=corr)
        for key, value in fields.items():
            setattr(wire.body(env, name), key, value)
        self.raw.send(env, payload)

    def error_code(self, env):
        self.assertEqual(env.type, pb.MSG_ERROR)
        return pb.ErrorCode.Name(env.error.code)

    def test_errors_and_drops(self):
        self.assertIsNone(self.start())
        ids, sim = self.ids, self.sim
        self.req('MSG_MMIO_READ_REQ', 99, 1, addr=0, size=4)
        env, _ = self.raw.recv()
        self.assertEqual((env.corr_id, self.error_code(env)),
                         (1, 'ERR_UNKNOWN_PORT'))
        self.req('MSG_MMIO_READ_REQ', ids['regs'], 2, addr=0, size=3)
        self.assertEqual(self.error_code(self.raw.recv()[0]),
                         'ERR_MALFORMED')
        self.req('MSG_MMIO_WRITE_REQ', ids['irq'], 3, addr=0, size=4)
        self.assertEqual(self.error_code(self.raw.recv()[0]),
                         'ERR_UNSUPPORTED')
        self.req('MSG_MEM_READ_REQ', ids['regs'], 4, addr=0, len=4)
        self.assertEqual(self.error_code(self.raw.recv()[0]),
                         'ERR_UNSUPPORTED')
        # events never draw an ERROR: unknown port, line out of range,
        # a sink-less port, time messages, RESET
        self.req('MSG_IRQ', 99, 0, line=0, level=True)
        self.req('MSG_GPIO_LEVEL', ids['gpio_in'], 0, line=9, level=True)
        self.req('MSG_GPIO_LEVEL', ids['gpio_out'], 0, line=0, level=True)
        self.raw.send(wire.make(pb, 'MSG_CLAIM'))
        self.raw.send(wire.make(pb, 'MSG_RESET'))
        # a duplicate seq is discarded
        self.req('MSG_MMIO_WRITE_REQ', ids['regs'], 5, addr=sim.SCRATCH,
                 size=4, value=7)
        dup = wire.make(pb, 'MSG_MMIO_WRITE_REQ', port=ids['regs'],
                        corr_id=6)
        dup.mmio_write_req.addr = sim.SCRATCH
        dup.mmio_write_req.size = 4
        dup.mmio_write_req.value = 8
        self.raw.send(dup, seq=self.raw.seq)
        # PING is answered in order with everything else
        ping = wire.make(pb, 'MSG_PING', corr_id=7)
        ping.ping.nonce = 0xabc
        self.raw.send(ping)
        env, _ = self.raw.recv()
        self.assertEqual((env.type, env.corr_id), (pb.MSG_MMIO_WRITE_RSP, 5))
        env, _ = self.raw.recv()
        self.assertEqual((env.type, env.corr_id, env.pong.nonce),
                         (pb.MSG_PONG, 7, 0xabc))
        self.assertEqual(sim.regs[sim.SCRATCH], 7)
        st = self.br.link.stats
        self.assertEqual((st['dropped'], st['bad_line'], st['duplicate'],
                          st['time_dropped']), (3, 1, 1, 1))
        self.assertFalse(self.br.is_down)
        # a gap takes the session DOWN
        self.raw.send(wire.make(pb, 'MSG_RESET'), seq=self.raw.seq + 2)
        self.assertTrue(self.br.wait_down(WAIT))
        self.assertIn('seq gap', self.br.down_reason)

    def test_framing_fault(self):
        self.assertIsNone(self.start())
        self.raw.sock.sendall(struct.pack('<I', wire.MAX_FRAME + 1))
        self.assertTrue(self.br.wait_down(WAIT))
        self.assertIn('framing fault', self.br.down_reason)
        self.assertIsNone(self.raw.recv())     # no ERROR, just the end

    def test_refused(self):
        env = wire.make(pb, 'MSG_REFUSE')
        env.refuse.code = pb.ERR_VERSION
        env.refuse.reason = 'major 1'
        exc = self.start(welcome=env)
        self.assertIsInstance(exc, link.Refused)
        self.assertEqual(exc.code, 'ERR_VERSION')

    def test_welcome_checks(self):
        exc = self.start(major=2)
        self.assertIsInstance(exc, link.LinkDown)
        self.assertIn('version', self.br.down_reason)

    def test_welcome_bad_binding(self):
        exc = self.start(names=['regs', 'nonexistent'])
        self.assertIsInstance(exc, link.LinkDown)
        self.assertIn('invalid', self.br.down_reason)

    def test_bye_unstarted(self):
        # no BYE before HELLO: an unstarted bridge only closes
        self.br.bye('never started')
        self.assertTrue(self.br.is_down)
        self.assertIsNone(self.raw.recv())

    def test_welcome_caps_not_offered(self):
        exc = self.start(caps={'time.lockstep': 1})
        self.assertIsInstance(exc, link.LinkDown)
        self.assertIn('not offered', self.br.down_reason)

    def test_heartbeat_down(self):
        self.br.close()
        self.raw.sock.close()
        a, b = socket.socketpair()
        self.raw = RawCoordinator(a)
        self.br = bridge.SimBridge(link.SocketTransport(b, private=True),
                                   'sim', self.sim, self.sim.ports(),
                                   heartbeat_ms=50, heartbeat_misses=2)
        self.assertIsNone(self.start())
        env, _ = self.raw.recv()        # a PING, then its CLOCK
        self.assertEqual(env.type, pb.MSG_PING)
        self.assertEqual(self.raw.recv()[0].type, pb.MSG_CLOCK)
        self.assertTrue(self.br.wait_down(WAIT))     # nothing answered
        self.assertIn('heartbeat', self.br.down_reason)


class Layering(unittest.TestCase):
    """The bridge is a layer-3 adapter over PeerLink (the user's choice
    for an in-process Python adapter): it uses the peer side of the
    Link API and the error types, nothing of the coordinator."""

    def test_imports(self):
        path = os.path.join(SRCDIR, 'pyqemu', 'link', 'bridge.py')
        with open(path, encoding='utf-8') as f:
            tree = ast.parse(f.read())
        local = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level:
                local |= {node.module} if node.module else \
                    {a.name for a in node.names}
        self.assertEqual(local, {'peer', 'errors'})

    def test_simport_checks(self):
        P = bridge.SimPort
        for bad in (P('', 'mmio', 'in'), P('x', 'uart', 'in'),
                    P('x', 'mmio', 'sideways'), P('x', 'mmio', 'out'),
                    P('x', 'mem', 'inout'), P('x', 'mmio', 'in', 1),
                    P('x', 'mem', 'in', -1), P('x', 'mmio', 'in', 0.0),
                    P('x', 'mmio', 'in', False), P('x', 'gpio', 'in'),
                    P('x', 'irq', 'out', -2), P('x', 'irq', 'out', True),
                    P('x', 'gpio', 'in', 1 << 32)):
            with self.assertRaises(ValueError, msg=repr(bad)):
                bad.check()
        for good in (P('r', 'mmio', 'in'), P('m', 'mem', 'in'),
                     P('g', 'gpio', 'inout', 4), P('i', 'irq', 'out', 1)):
            good.check()
        sim = make_stub()()
        a, b = link.socketpair()
        try:
            with self.assertRaises(ValueError):
                bridge.SimBridge(b, 'sim', sim, [P('r', 'mmio', 'in'),
                                                 P('r', 'mem', 'in')])
            with self.assertRaises(TypeError):
                bridge.SimBridge(b, 'sim', sim, [('r', 'mmio', 'in')])
        finally:
            a.close()
            b.close()


class ChildProcess(unittest.TestCase):
    """The bridge and its simulator in another process, over a passed
    socketpair descriptor."""

    def test_child(self):
        coord = link.Coordinator(default_deadline_ms=2000)
        compose(coord)
        mine, theirs = socket.socketpair()
        coord.attach(link.SocketTransport(mine, private=True))
        child = subprocess.Popen(
            [sys.executable, os.path.realpath(__file__), '--gendir',
             GENDIR, '--child', str(theirs.fileno())],
            pass_fds=[theirs.fileno()], stdout=subprocess.PIPE)
        theirs.close()
        stub = Cpu()
        c_end, p_end = link.socketpair()
        cpu = None
        try:
            coord.attach(c_end)
            cpu = link.PeerLink(p_end, 'cpu', stub.ports(),
                                clock=lambda: 500)
            cpu.start(WAIT)
            self.assertEqual(coord.wait_peer('sim').peer_kind,
                             'PEER_FOREIGN')
            self.assertEqual(cpu.mmio_read('bus', 0, 4), 0x53545542)
            cpu.mmio_write('bus', 0x04, 4, 1)
            cpu.mmio_write('bus', 0x0c, 4, 1)
            self.assertEqual(stub.irq, [(0, True, 1020)])
        finally:
            coord.close('done')
            if cpu is not None:
                cpu.close()
            try:
                out, _ = child.communicate(timeout=WAIT * 2)
            except subprocess.TimeoutExpired:
                child.kill()
                child.communicate()
                raise
        self.assertEqual(child.returncode, 0)
        report = json.loads(out)
        self.assertEqual(report['down_reason'], 'bye received: done')
        self.assertEqual(report['log'], [['read', 0, 0x53545542, 1000],
                                         ['write', 4, 1, 1010],
                                         ['write', 0xc, 1, 1020]])


def child_main(fd):
    """The child side of ChildProcess: run until the coordinator ends
    the session, then report on stdout."""
    sim = make_stub()()
    sock = socket.socket(fileno=fd)
    br = bridge.SimBridge(link.SocketTransport(sock, private=True), 'sim',
                          sim, sim.ports())
    br.start(WAIT)
    br.wait_down(30)
    br.close()
    json.dump({'down_reason': br.down_reason, 'log': sim.log}, sys.stdout)
    return 0 if br.down_reason else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--gendir', help='protoc --python_out directory')
    parser.add_argument('--protoc', help='protoc to generate the schema')
    parser.add_argument('--child', type=int, help=argparse.SUPPRESS)
    args, rest = parser.parse_known_args()
    reason = setup(args.gendir, args.protoc)
    if reason:
        print(f'SKIP: {reason}', file=sys.stderr)
        sys.exit(SKIP)
    if args.child is not None:
        sys.exit(child_main(args.child))
    unittest.main(argv=[sys.argv[0]] + rest, verbosity=2)


if __name__ == '__main__':
    main()
