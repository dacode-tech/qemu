#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# A runnable example of a Python peripheral (U30): a small counter-like
# Peripheral subclass hosted by Machine.add_peripheral() in a
# Machine.local() construction hook.  It demonstrates MMIO register
# reads and writes, reset restoring the reset values, an instance
# destroyed inside the hook, a second instance reusing its name and
# address, and teardown at Machine.close().  It has no irq_out: Python
# peripherals have no IRQ path in v0 (U230 resolved option B); Device.irq_out
# is C-only.  API: .agents/knowledge/patterns/python-peripheral-api.md;
# gate: tests/pyqemu/test_peripheral.py.
#
# The script needs a build tree with the arm-softmmu Python extension
# and the source checkout plus this directory on PYTHONPATH, e.g. with
# the build's pyvenv:
#
#   PYTHONPATH=<build>/pyqemu:<source>/tests/pyqemu:<source> \
#       <build>/pyvenv/bin/python3 tests/pyqemu/peripheral_example.py arm

import json
import sys

from pyqemu.board import (
    AccessSize,
    Machine,
    MMIORegion,
    Peripheral,
    PeripheralDecodeError,
)

TARGET = sys.argv[1] if len(sys.argv) > 1 else 'arm'
CPU_TYPE = 'cortex-a15-arm-cpu'
BASE = 0x4000_0000
TEMP_BASE = BASE + 0x1000
MASK32 = 0xffff_ffff

REG_COUNT = 0x0
REG_STEP = 0x4
REG_TICK = 0x8


class Counter(Peripheral):
    """
    One 0x10-byte region of 32-bit registers: COUNT at 0x0 (read/write),
    STEP at 0x4 (read/write) and TICK at 0x8 (a read returns COUNT; a
    write adds STEP to COUNT modulo 2**32).  Any other offset is a
    PeripheralDecodeError.  COUNT and STEP reset to the constructor's
    start and step.  ``events`` records realize, reset and unrealize for
    the example's output.
    """

    REGIONS = (MMIORegion('regs', 0x10, valid=AccessSize(4, 4),
                          impl=AccessSize(4, 4)),)

    def __init__(self, start=0, step=1):
        self.start = start & MASK32
        self.reset_step = step & MASK32
        self.value = self.start
        self.step = self.reset_step
        self.events = []

    def realize(self):
        self.events.append('realize')

    def reset(self, kind):
        self.events.append(f'reset {kind.name}')
        self.value = self.start
        self.step = self.reset_step

    def unrealize(self):
        self.events.append('unrealize')

    def read(self, region, offset, size, attrs):
        if offset == REG_COUNT:
            return self.value
        if offset == REG_STEP:
            return self.step
        if offset == REG_TICK:
            return self.value
        raise PeripheralDecodeError(f'no register at {offset:#x}')

    def write(self, region, offset, value, size, attrs):
        if offset == REG_COUNT:
            self.value = value & MASK32
        elif offset == REG_STEP:
            self.step = value & MASK32
        elif offset == REG_TICK:
            self.value = (self.value + self.step) & MASK32
        else:
            raise PeripheralDecodeError(f'no register at {offset:#x}')


def _read_u32(m, addr):
    try:
        return int.from_bytes(m.memory.read(addr, 4), 'little')
    except Exception as exc:  # pylint: disable=broad-except
        return [type(exc).__name__, getattr(exc, 'result', None)]


def _write_u32(m, addr, value):
    try:
        m.memory.write(addr, value.to_bytes(4, 'little'))
        return 'ok'
    except Exception as exc:  # pylint: disable=broad-except
        return [type(exc).__name__, getattr(exc, 'result', None)]


def main():
    state = {}
    held = {}

    def build(m):
        """Run inside the construction hook, before machine-ready."""
        m.add_cpu(CPU_TYPE)
        counter = Counter(start=7, step=3)
        held['counter'] = counter
        held['dev'] = m.add_peripheral(counter, name='counter0', base=BASE)
        # A second instance, destroyed inside the hook: its unrealize()
        # runs and its name and address are free again.
        temp = Counter(start=0x20)
        held['temp'] = temp
        temp_dev = m.add_peripheral(temp, name='temp0', base=TEMP_BASE)
        state['temp_read'] = _read_u32(m, TEMP_BASE)
        temp_dev.destroy()
        state['temp_destroyed'] = [temp_dev.closed, list(temp.events)]
        replacement = Counter(start=0x30, step=4)
        held['replacement'] = replacement
        rdev = m.add_peripheral(replacement, name='temp0', base=TEMP_BASE)
        state['replacement_path'] = rdev.path

    # The context manager closes the machine (qemu_cleanup()) at exit.
    with Machine.local(TARGET, build) as m:
        dev = held['dev']
        counter = held['counter']
        replacement = held['replacement']
        state['machine'] = [m.path, m.phase]
        state['device'] = [dev.path, dev.type, len(dev.mmio)]
        state['initial'] = {
            'count': _read_u32(m, BASE + REG_COUNT),
            'step': _read_u32(m, BASE + REG_STEP),
        }
        _write_u32(m, BASE + REG_COUNT, 42)
        _write_u32(m, BASE + REG_STEP, 5)
        state['after_write'] = {
            'count': _read_u32(m, BASE + REG_COUNT),
            'step': _read_u32(m, BASE + REG_STEP),
        }
        state['tick_write'] = _write_u32(m, BASE + REG_TICK, 0)
        state['after_tick'] = _read_u32(m, BASE + REG_COUNT)
        _write_u32(m, BASE + REG_COUNT, MASK32)
        state['after_mask'] = _read_u32(m, BASE + REG_COUNT)
        state['decode_error'] = _read_u32(m, BASE + 0xc)
        # the replacement instance is independent of the counter
        _write_u32(m, TEMP_BASE, 0x99)
        state['replacement_written'] = _read_u32(m, TEMP_BASE)
        state['counter_independent'] = _read_u32(m, BASE + REG_COUNT)
        # Reset the whole machine while stopped: every counter returns
        # to its constructor's start and step values.
        m.reset()
        state['after_reset'] = {
            'count': _read_u32(m, BASE + REG_COUNT),
            'step': _read_u32(m, BASE + REG_STEP),
            'replacement_count': _read_u32(m, TEMP_BASE),
        }
        state['events_before_close'] = {
            'counter': list(counter.events),
            'temp': list(held['temp'].events),
            'replacement': list(replacement.events),
        }

    state['closed_phase'] = m.phase
    state['events_after_close'] = {
        'counter': list(held['counter'].events),
        'temp': list(held['temp'].events),
        'replacement': list(held['replacement'].events),
    }
    print(json.dumps(state, indent=2, sort_keys=True))


if __name__ == '__main__':
    main()
