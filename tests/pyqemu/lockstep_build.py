# SPDX-License-Identifier: GPL-2.0-or-later
#
# Guests and hand-built peers for tests/pyqemu/test_lockstep.py (U47).
#
# - Build callables for Machine.spawn ("lockstep_build:count", ...): one
#   Cortex-A15 running a small A32 program from RAM at 0.
# - child_main(): a lockstep peer launched by the test itself (not by
#   Machine.spawn) for the scenarios that need link ports: it builds the
#   machine with Machine._local, connects the link through
#   pyqemu.board._ChildLink with ports whose handlers only touch Python
#   state (a GPIO line into and out of a Python peripheral, an MMIO
#   target), runs, and prints one JSON line.  These handlers do not
#   call QEMU, and the GPIO sender sends from its callback; the G3 port
#   service of Python peripherals (U217, D44: LINK_PORTS served under
#   the BQL by the link thread, sends queued) is not used here.  The
#   test-only hook calls (_test_inject, _test_hold_park) are used here
#   only, never by pyqemu itself.
#
# It imports pyqemu.board (pure Python) and never an extension itself.
# The A32 encodings were checked with llvm-mc -triple=armv7a.

import json
import resource
import select
import socket
import struct
import sys
import threading
import time

from pyqemu.board import AccessSize, MMIORegion, Peripheral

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
# r1 = PERIPH_BASE; loop: r0 += 1; every 256 iterations "str r0, [r1]"
# (a GPIO toggle across the link); b loop
GPIO = struct.pack('<5I', 0xe3a01101, 0xe2800001, 0xe31000ff, 0x05810000,
                   0xeafffffb)
PROGRAMS = {'count': COUNT, 'wfi': WFI, 'gpio': GPIO}


def _base(m, program):
    m.add_cpu(CPU_TYPE)
    m.add_ram('sram', 0, 0x1_0000)
    m.memory.write(0, PROGRAMS[program])


def count(m):
    """The counting loop."""
    _base(m, 'count')


def wfi(m):
    """The idle guest."""
    _base(m, 'wfi')


def instructions(r0, pc):
    """Instructions the counting loop ran from reset, from r0 and PC."""
    return 2 * r0 if pc == 0 else 2 * r0 - 1


class GpioOut(Peripheral):
    """A guest write toggles line 0 of the link port "gpio"."""

    REGIONS = (MMIORegion('regs', 0x10, valid=AccessSize(4, 4),
                          impl=AccessSize(4, 4)),)

    def __init__(self):
        self.link = None
        self.level = False
        self.sent = []

    def reset(self, kind):
        self.level = False

    def read(self, region, offset, size, attrs):
        return 0

    def write(self, region, offset, value, size, attrs):
        link = self.link
        if link is None or link.is_down:
            return
        self.level = not self.level
        # the vCPU thread inside an MMIO access: an icount-exact stamp
        self.sent.append(link.clock())
        try:
            link.set_level('gpio', 0, self.level)
        except Exception:  # pylint: disable=broad-except
            pass


def child_main():
    """A hand-built lockstep peer; see the module comment."""
    # pylint: disable=too-many-locals,too-many-statements
    # pylint: disable=import-outside-toplevel
    from pyqemu.board import Machine, _ChildLink
    from pyqemu.link import Port, SocketTransport, load_schema
    cfg = json.loads(sys.argv[1])
    link_fd = int(sys.argv[2])
    out = {'events': [], 'reads': []}
    load_schema(cfg['gendir'])
    gpio_out = GpioOut()

    def build(m):
        _base(m, cfg['program'])
        if cfg['program'] == 'gpio':
            m.add_peripheral(gpio_out, name='gpio-out', base=PERIPH_BASE)

    m = Machine._local(cfg['target'], build, {'icount': cfg['icount']}, [])
    state = {}

    def on_gpio(line, level, vtime_ns):
        out['events'].append([line, level, vtime_ns,
                              state['link'].vclock.now()])

    def on_read(addr, size):
        vc = state['link'].vclock
        snap = vc.snapshot()
        if cfg.get('probe'):
            vc._test_inject('probe')
        out['reads'].append([addr, vc.now(), snap])
        return addr & 0xffff_ffff

    ports = []
    for name in cfg.get('ports', ()):
        if name == 'gpio_in':
            ports.append(Port('gpio', 'gpio', 'in', 1, event=on_gpio))
        elif name == 'gpio_out':
            ports.append(Port('gpio', 'gpio', 'out', 1))
        elif name == 'mmio':
            ports.append(Port('regs', 'mmio', 'in', read=on_read,
                              write=lambda a, s, v: None))
    sock = socket.socket(fileno=link_fd)
    link = _ChildLink(m, SocketTransport(sock, private=True), cfg['peer_id'],
                      cfg.get('lockstep', True), ports,
                      heartbeat_ms=cfg.get('heartbeat_ms', 1000))
    state['link'] = link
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
    gpio_out.link = link.peer
    if cfg.get('sleep_before_run'):
        time.sleep(cfg['sleep_before_run'])
    out['status'] = m.run()
    out['stop_reason'] = link.stop_reason
    out['final'] = vc.snapshot() if vc is not None else None
    out['time_status'] = link.peer.time_status()
    out['sent'] = gpio_out.sent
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
