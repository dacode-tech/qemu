# SPDX-License-Identifier: GPL-2.0-or-later
#
# Guests, Python peripherals and hand-built peers for
# tests/pyqemu/test_lockstep.py (U47, U250).
#
# - Build callables for Machine.spawn ("lockstep_build:count", ...): one
#   Cortex-A15 running a small A32 program from RAM at 0.
# - The link-port scenarios (U250) are spawned children too: their
#   Python peripherals declare LINK_PORTS and are served by the G3 port
#   service (U217, D44; served under the BQL by the link reader thread,
#   sends queued and sent by the child's service thread):
#   "gpio_src"/"gpio_sink" (T2: a GPIO line across the link, echoed
#   back with the receiver's stamp) and "timer_target" (T3: a link MMIO
#   read while WAITING raises an IRQ output into a QEMU device that
#   arms a QEMU_CLOCK_VIRTUAL timer at that instant, whose interrupt the
#   guest records).  U301 (D46): "late_src"/"hold_sink" (late events
#   and their application times) and "poke_src"/"event_timer" (Q8 (a)
#   for a link event received while WAITING: a QMP read of the source's
#   POKE register sends it; the sink's IRQ output starts the RNG).
#   Results are read over QMP (HMP xp of RAM and of the peripherals'
#   registers).
# - child_main(): a lockstep peer launched by the test itself (not by
#   Machine.spawn) for the scenarios that need a scripted coordinator or
#   the test-only hook calls (T6, T7, T8): it builds the machine with
#   Machine._local, connects the link through pyqemu.board._ChildLink
#   without ports, runs, and prints one JSON line.  The test-only hook
#   call _test_hold_park is used here only, never by pyqemu itself.
#
# It imports pyqemu.board (pure Python) and never an extension itself.
# The A32 encodings were checked with llvm-mc -triple=armv7a
# (-mcpu=cortex-a15 for TIMER, linked with ld.lld at 0).

import json
import resource
import select
import socket
import struct
import sys
import threading
import time

from pyqemu.board import (
    AccessSize,
    Device,
    LinkPort,
    MMIORegion,
    Peripheral,
    PeripheralDecodeError,
)

CPU_TYPE = 'cortex-a15-arm-cpu'
PERIPH_BASE = 0x4000_0000
# "add r0, r0, #1; b 0": after I instructions from reset r0 = ceil(I/2)
# and the PC is 0 for even I, 4 for odd I.
COUNT = struct.pack('<2I', 0xe2800001, 0xeafffffd)
# CNTP_TVAL = 1000 ticks (16 us at 62.5 MHz), CNTP_CTL = enable, then
# "wfi; b wfi": an idle vCPU with one virtual timer (its line is not
# connected), as tests/pyqemu/test_vclock.py
WFI = struct.pack('<7I', 0xe30003e8, 0xe3400000, 0xee0e0f12, 0xe3a00001,
                  0xee0e0f32, 0xe320f003, 0xeafffffd)
# r1 = PERIPH_BASE; loop (at 4): r0 += 1; every 256 iterations "str r0,
# [r1]" (a GPIO toggle across the link); b loop.  The k-th store is
# instruction 1024 * k from reset: one every GPIO_PERIOD instructions
GPIO = struct.pack('<5I', 0xe3a01101, 0xe2800001, 0xe31000ff, 0x05810000,
                   0xeafffffb)
GPIO_PERIOD = 1024
# T3's target (U250).  Vectors at 0 (reset -> main, IRQ -> isr); main
# (0x20): r1 = RNG_BASE, SHORTS = 1 (stop on VALRDY), INTENSET = 1, r0 =
# 0, "cpsie i"; loop (0x3c): "add r0, r0, #1; b loop".  isr (0x44): r2:r3
# = CNTVCT, then at RESULT: +4 r0, +8 lr (the interrupted PC + 4), +12/16
# CNTVCT, +0 count += 1; INTENCLR = 1, EVENT_VALRDY = 0; "subs pc, lr,
# #4".  The loop uses r0 only, the ISR r1-r3.
RNG_BASE = 0x4000_d000
RESULT = 0x8000
TIMER = struct.pack(
    '<33I',
    0xea000006, 0xeafffffe, 0xeafffffe, 0xeafffffe,     # vectors
    0xeafffffe, 0xeafffffe, 0xea000009, 0xeafffffe,
    0xe30d1000, 0xe3441000, 0xe3a02001, 0xe5812200,     # 0x20 main
    0xe5812304, 0xe3a00000, 0xf1080080,
    0xe2800001, 0xeafffffd,                             # 0x3c loop
    0xec532f1e, 0xe3a01902, 0xe5810004, 0xe581e008,     # 0x44 isr
    0xe581200c, 0xe5813010, 0xe5912000, 0xe2822001,
    0xe5812000, 0xe30d1000, 0xe3441000, 0xe3a02001,
    0xe5812308, 0xe3a02000, 0xe5812100, 0xe25ef004)
TIMER_LOOP = 0x3c
PROGRAMS = {'count': COUNT, 'wfi': WFI, 'gpio': GPIO, 'timer': TIMER}
# the event records a peripheral keeps (two words each from RECORDS: the
# sender's vtime_ns; from APPLIED, U301: link_event's applied_ns)
MAX_RECORDS = 1024
RECORDS = 0x1000
APPLIED = RECORDS + 8 * MAX_RECORDS
_RECORD_REGION = MMIORegion('regs', RECORDS + 16 * MAX_RECORDS,
                            valid=AccessSize(4, 4), impl=AccessSize(4, 4))
# U301: a read here makes a PokeSrc toggle its "gpio" line (over QMP)
POKE = 0x18


def _base(m, program):
    cpu = m.add_cpu(CPU_TYPE)
    m.add_ram('sram', 0, 0x1_0000)
    m.memory.write(0, PROGRAMS[program])
    return cpu


def count(m):
    """The counting loop."""
    _base(m, 'count')


def count4(m):
    """Four CPUs running the counting loop (D75: spawn passes cpus=4)."""
    for _ in range(4):
        m.add_cpu(CPU_TYPE)
    m.add_ram('sram', 0, 0x1_0000)
    m.memory.write(0, COUNT)


def wfi(m):
    """The idle guest."""
    _base(m, 'wfi')


def instructions(r0, pc):
    """Instructions the counting loop ran from reset, from r0 and PC."""
    return 2 * r0 if pc == 0 else 2 * r0 - 1


class _Records(Peripheral):
    """
    Level events in order, read over QMP: 0x00 COUNT, 0x04 ORDER (1
    while event i carried level i % 2 == 0), 0x08 the handle's "sent",
    0x0c its "dropped", 0x10 its "queued"; from RECORDS two words per
    event (the low and high half of its vtime_ns), from APPLIED (U301)
    two per event (its applied_ns).  ``sends`` is counted by the
    subclass.
    """

    REGIONS = (_RECORD_REGION,)

    def __init__(self):
        self.vtimes = []
        self.applied = []
        self.order = 1
        self.sends = 0

    def reset(self, kind):
        self.vtimes = []
        self.applied = []
        self.order = 1
        self.sends = 0

    def _record(self, level, vtime_ns, applied_ns):
        if level != (len(self.vtimes) % 2 == 0):
            self.order = 0
        if len(self.vtimes) < MAX_RECORDS:
            self.vtimes.append(vtime_ns)
            self.applied.append(applied_ns)

    def read(self, region, offset, size, attrs):
        if offset >= RECORDS:
            table = self.vtimes
            if offset >= APPLIED:
                table, offset = self.applied, offset - APPLIED + RECORDS
            i, half = divmod(offset - RECORDS, 8)
            v = table[i] if i < len(table) else 0
            return (v >> 32) if half else v & 0xffff_ffff
        stats = self.handle.stats
        return {0x00: len(self.vtimes), 0x04: self.order,
                0x08: stats['sent'], 0x0c: stats['dropped'],
                0x10: stats['queued'], 0x14: self.sends}.get(offset, 0)

    def write(self, region, offset, value, size, attrs):
        pass


class GpioSrc(_Records):
    """
    T2's source: a guest write toggles line 0 of the link port "gpio"
    (queued by the handle, stamped when the write callback returns);
    0x14 counts them.  The records are the echoes received on "echo":
    the sink's stamps of the moments it received each event.
    """

    LINK_PORTS = (LinkPort('gpio', 'gpio', 'out', 1),
                  LinkPort('echo', 'gpio', 'in', 1))

    def __init__(self):
        super().__init__()
        self.level = False

    def reset(self, kind):
        super().reset(kind)
        self.level = False

    def write(self, region, offset, value, size, attrs):
        if offset == 0:
            self.level = not self.level
            self.sends += 1
            self.handle.set_level('gpio', 0, self.level)

    def link_event(self, port, line, level, vtime_ns, applied_ns):
        self._record(level, vtime_ns, applied_ns)


class GpioSink(_Records):
    """
    T2's sink: records each event on "gpio" (its vtime_ns, the sender's
    stamp) and echoes its level on "echo" from the same callback, so the
    echo carries the virtual time at which this side received the event
    (stamped by the extension when the callback returns, under the BQL).
    """

    LINK_PORTS = (LinkPort('gpio', 'gpio', 'in', 1),
                  LinkPort('echo', 'gpio', 'out', 1))

    def link_event(self, port, line, level, vtime_ns, applied_ns):
        self._record(level, vtime_ns, applied_ns)
        self.sends += 1
        self.handle.set_level('echo', 0, level)


class LimitedSrc(GpioSrc):
    """
    U301's late-event source: as GpioSrc, but only the first LIMIT guest
    writes toggle the line (the later ones are ignored), so the run
    ends with quanta that carry no event and the receiver's CLOCK
    reports every one.  LIMIT events span 1.6 ms of virtual time.
    """

    LIMIT = 200
    LINK_PORTS = (LinkPort('gpio', 'gpio', 'out', 1),)

    def write(self, region, offset, value, size, attrs):
        if offset == 0 and self.sends < self.LIMIT:
            super().write(region, offset, value, size, attrs)


class HoldSink(_Records):
    """
    U301's late-event sink: records each event on "gpio" (the sender's
    stamp and link_event's applied_ns, this side's virtual time at
    which the event was applied).  On the first event it queues an MMIO
    read on "hold", an mmio out port the composition leaves unlinked:
    the request fails at once and its completion, a callback on the
    child's service thread, holds this machine's BQL for HOLD_S
    seconds (test-only; a real model must not block in a callback).
    Meanwhile the guest's busy loop, which needs no BQL, runs to its
    grant boundary, and the link reader receives the next event and
    waits for the BQL: the virtual clock it can read at receipt lags
    (icount updates the shared count only when a vCPU slice ends), the
    one read under the BQL when the event is applied is the boundary.
    0x18 HOLDS counts the completed holds.
    """

    HOLD_S = 0.3
    LINK_PORTS = (LinkPort('gpio', 'gpio', 'in', 1),
                  LinkPort('hold', 'mmio', 'out'))

    def __init__(self):
        super().__init__()
        self.asked = False
        self.holds = 0

    def link_event(self, port, line, level, vtime_ns, applied_ns):
        self._record(level, vtime_ns, applied_ns)
        if not self.asked:
            self.asked = True
            self.handle.mmio_read('hold', 0, 4, self._hold)

    def _hold(self, value, error):
        time.sleep(self.HOLD_S)
        self.holds += 1

    def read(self, region, offset, size, attrs):
        if offset == 0x18:
            return self.holds
        return super().read(region, offset, size, attrs)


class PokeSrc(_Records):
    """
    U301's Q8 (a) source: a read at POKE (HMP xp over QMP, on the main
    loop, also while WAITING) toggles line 0 of "gpio", stamped when the
    read callback returns: at the WAITING instant while parked.  0x14
    counts the toggles.
    """

    LINK_PORTS = (LinkPort('gpio', 'gpio', 'out', 1),)

    def __init__(self):
        super().__init__()
        self.level = False

    def reset(self, kind):
        super().reset(kind)
        self.level = False

    def read(self, region, offset, size, attrs):
        if offset == POKE:
            self.level = not self.level
            self.sends += 1
            self.handle.set_level('gpio', 0, self.level)
            return int(self.level)
        return super().read(region, offset, size, attrs)


class EventTimer(_Records):
    """
    U301's Q8 (a) sink: records each event on "gpio" and drives IRQ
    output 0 with its level (committed under the BQL when link_event
    returns); the output is the nRF51 RNG's "tep_start", which arms the
    RNG's QEMU_CLOCK_VIRTUAL timer at the current virtual time.
    """

    IRQ_OUTPUTS = 1
    LINK_PORTS = (LinkPort('gpio', 'gpio', 'in', 1),)

    def reset(self, kind):
        super().reset(kind)
        self.handle.set_irq(0, False)

    def link_event(self, port, line, level, vtime_ns, applied_ns):
        self._record(level, vtime_ns, applied_ns)
        self.handle.set_irq(0, level)


class TimerPort(Peripheral):
    """
    T3's target: the link port "regs" serves this region.  A read at a
    non-zero offset returns the offset, counts it (0x00) and raises IRQ
    output 0 (committed under the BQL when the callback returns), which
    is the nRF51 RNG's "tep_start": the RNG arms its QEMU_CLOCK_VIRTUAL
    timer then, at the current virtual time.
    """

    REGIONS = (MMIORegion('regs', 0x100, valid=AccessSize(4, 4),
                          impl=AccessSize(4, 4)),)
    IRQ_OUTPUTS = 1
    LINK_PORTS = (LinkPort('regs', 'mmio', 'in', region='regs'),)

    def __init__(self):
        self.reads = 0

    def reset(self, kind):
        self.reads = 0
        self.handle.set_irq(0, False)

    def read(self, region, offset, size, attrs):
        if offset == 0:
            return self.reads
        self.reads += 1
        self.handle.set_irq(0, True)
        return offset

    def write(self, region, offset, value, size, attrs):
        raise PeripheralDecodeError(f'no write at {offset:#x}')


def gpio_src(m):
    """T2's peer a: the GPIO guest and a GpioSrc "src" at PERIPH_BASE."""
    _base(m, 'gpio')
    m.add_peripheral(GpioSrc(), name='src', base=PERIPH_BASE)


def gpio_sink(m):
    """T2's peer b: the counting loop and a GpioSink "sink"."""
    _base(m, 'count')
    m.add_peripheral(GpioSink(), name='sink', base=PERIPH_BASE)


def late_src(m):
    """U301's peer a: the GPIO guest and a LimitedSrc "src"."""
    _base(m, 'gpio')
    m.add_peripheral(LimitedSrc(), name='src', base=PERIPH_BASE)


def hold_sink(m):
    """U301's peer b: the counting loop and a HoldSink "sink"."""
    _base(m, 'count')
    m.add_peripheral(HoldSink(), name='sink', base=PERIPH_BASE)


def poke_src(m):
    """U301's Q8 (a) peer a: the counting loop and a PokeSrc "src"."""
    _base(m, 'count')
    m.add_peripheral(PokeSrc(), name='src', base=PERIPH_BASE)


def _rng(m, cpu):
    rng = Device('nrf51_soc.rng', period_unfiltered_us=0)
    m.attach(rng, name='rng')
    rng.mmio[0].map(RNG_BASE)
    rng.irq_out[0].connect(cpu._gpio_in(0))  # pylint: disable=W0212
    return rng


def event_timer(m):
    """
    U301's Q8 (a) peer b: the TIMER guest and RNG as timer_target, the
    RNG started by IRQ output 0 of an EventTimer "et", i.e. by a link
    event instead of a link MMIO read.
    """
    rng = _rng(m, _base(m, 'timer'))
    et = m.add_peripheral(EventTimer(), name='et', base=PERIPH_BASE)
    et.irq_out[0].connect(rng.gpio_in(0, 'tep_start'))


def timer_target(m):
    """
    T3's peer: the TIMER guest; an nRF51 RNG at RNG_BASE with a period
    of 0 us (its timer is due at the instant it is started) whose IRQ is
    the CPU's IRQ input; a TimerPort "tp" at PERIPH_BASE whose IRQ
    output 0 starts the RNG.
    """
    rng = _rng(m, _base(m, 'timer'))
    tp = m.add_peripheral(TimerPort(), name='tp', base=PERIPH_BASE)
    tp.irq_out[0].connect(rng.gpio_in(0, 'tep_start'))


def child_main():
    """A hand-built lockstep peer; see the module comment."""
    # pylint: disable=too-many-locals,too-many-statements
    # pylint: disable=import-outside-toplevel
    from pyqemu.board import Machine, _ChildLink
    from pyqemu.link import SocketTransport, load_schema
    cfg = json.loads(sys.argv[1])
    link_fd = int(sys.argv[2])
    out = {}
    load_schema(cfg['gendir'])

    def build(m):
        _base(m, cfg['program'])

    m = Machine._local(cfg['target'], build, {'icount': cfg['icount']}, [])
    sock = socket.socket(fileno=link_fd)
    link = _ChildLink(m, SocketTransport(sock, private=True), cfg['peer_id'],
                      cfg.get('lockstep', True),
                      heartbeat_ms=cfg.get('heartbeat_ms', 1000))
    vc = link.vclock
    if cfg.get('second_attach'):
        try:
            m._attach_vclock()
            out['second_attach'] = 'ok'
        except RuntimeError as exc:
            out['second_attach'] = str(exc)
    if cfg.get('hold_park'):
        def release():
            # T6: hold the parks after the first one; once a second
            # grant came in during PARKING, let the park run: it must
            # resume without a WAITING
            deadline = time.monotonic() + 120
            fd = vc.wake_fd()
            while time.monotonic() < deadline:
                vc.wake_clear()
                if vc.snapshot()['waits']:
                    break
                select.select([fd], [], [], 0.05)
            vc._test_hold_park(True)
            while time.monotonic() < deadline:
                vc.wake_clear()
                s = vc.snapshot()
                if s['state'] == 'parking' and s['grants'] >= 2:
                    out['held'] = [s, vc.now()]
                    time.sleep(0.3)
                    out['held_later'] = [vc.snapshot(), vc.now()]
                    vc._test_hold_park(False)
                    return
                select.select([fd], [], [], 0.05)
        threading.Thread(target=release, daemon=True).start()
    if cfg.get('down_before_arm'):
        # the review's race, made deterministic: the handshake returns
        # only once the session is DOWN, i.e. after the DOWN hook ran
        # and before _ChildLink.start arms the stop
        peer_start = link.peer.start

        def start(timeout):
            peer_start(timeout)
            link.peer.wait_down(30)
            return link.peer
        link.peer.start = start
    link.start(30)
    if cfg.get('sleep_before_run'):
        time.sleep(cfg['sleep_before_run'])
    out['status'] = m.run()
    out['stop_reason'] = link.stop_reason
    out['final'] = vc.snapshot() if vc is not None else None
    out['time_status'] = link.peer.time_status()
    if vc is not None:
        vc.detach()
        out['post_grant_after_detach'] = vc.post_grant(1000)
    time_thread = None if link.peer._time is None else \
        link.peer._time.thread
    link.finish()
    out['time_thread_alive'] = None if time_thread is None else \
        time_thread.is_alive()
    out['released'] = None if vc is None else vc.released
    m.close()
    r = resource.getrusage(resource.RUSAGE_SELF)
    out['cpu_s'] = r.ru_utime + r.ru_stime
    print(json.dumps(out), flush=True)


if __name__ == '__main__':
    child_main()
