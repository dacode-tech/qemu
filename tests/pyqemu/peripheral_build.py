# SPDX-License-Identifier: GPL-2.0-or-later
#
# Python peripherals for tests/pyqemu/test_peripheral.py (U27-U29).  The
# test's child processes import this module inside the pyqemu-board
# construction hook; it imports pyqemu.board (pure Python) and never an
# extension itself.

import struct
import threading

from pyqemu.board import (
    AccessSize,
    Endian,
    MMIORegion,
    Peripheral,
    PeripheralAccessDenied,
    PeripheralAccessError,
    PeripheralBusError,
    PeripheralDecodeError,
)

CPU_TYPE = 'cortex-a15-arm-cpu'
BASE = 0x4000_0000
PSCI_CONDUIT_HVC = 2
# An A32 program at 0: r1 = BASE, r2 = [r1], [r1 + 4] = r2, then PSCI
# SYSTEM_OFF through "hvc #0" (as tests/pyqemu/highlevel_build.py)
# and "b .".
VCPU_PROGRAM = struct.pack('<8I', 0xe3001000, 0xe3441000, 0xe5912000,
                           0xe5812004, 0xe3000008, 0xe3480400, 0xe1400070,
                           0xeafffffe)
# U224/U29: r1 = BASE, then "ldr r2, [r1]" and "b" back to it forever:
# the vCPU is inside or entering a peripheral read whenever it runs.
SPIN_PROGRAM = struct.pack('<4I', 0xe3001000, 0xe3441000, 0xe5912000,
                           0xeafffffd)


class Regs(Peripheral):
    """
    Four 32-bit registers at 0x0-0xc of one little-endian region; reads
    and writes are recorded as (op, region, offset, size[, value]).
    """

    REGIONS = (MMIORegion('regs', 0x10, valid=AccessSize(1, 4),
                          impl=AccessSize(1, 4)),)

    def __init__(self, start=0):
        self.start = start
        self.regs = [start, 0, 0, 0]
        self.calls = []
        self.threads = set()

    def reset(self, kind):
        # register 0 resets to start
        self.regs = [self.start, 0, 0, 0]

    def read(self, region, offset, size, attrs):
        self.calls.append(['r', region, offset, size])
        self.threads.add(threading.get_ident())
        if offset % 4 or size != 4:
            raise PeripheralDecodeError(f'no register at {offset:#x}/{size}')
        return self.regs[offset // 4]

    def write(self, region, offset, value, size, attrs):
        self.calls.append(['w', region, offset, size, value])
        self.threads.add(threading.get_ident())
        if offset % 4 or size != 4:
            raise PeripheralDecodeError(f'no register at {offset:#x}/{size}')
        self.regs[offset // 4] = value


class Pattern(Peripheral):
    """
    Regions of 0x10 bytes whose read returns PATTERN + offset and whose
    writes are recorded; the access sizes and endianness are per test.
    """

    PATTERN = 0x11223344

    def __init__(self, *regions):
        self.REGIONS = tuple(regions)
        self.calls = []
        self.attrs = []

    def reset(self, kind):
        self.calls = []

    def read(self, region, offset, size, attrs):
        self.calls.append(['r', region, offset, size])
        self.attrs.append(attrs)
        return self.PATTERN + offset

    def write(self, region, offset, value, size, attrs):
        self.calls.append(['w', region, offset, size, value])


def pattern(name='p', size=0x10, endian=Endian.LITTLE, valid=(1, 8),
            impl=(1, 8), unaligned=False):
    return MMIORegion(name, size, endian=endian,
                      valid=AccessSize(valid[0], valid[1], unaligned),
                      impl=AccessSize(impl[0], impl[1], unaligned))


class Value(Peripheral):
    """One region whose every read returns VALUE (a tag of the device)."""

    REGIONS = (MMIORegion('v', 0x10, valid=AccessSize(4, 4),
                          impl=AccessSize(4, 4)),)

    def __init__(self, value):
        self.value = value

    def reset(self, kind):
        pass

    def read(self, region, offset, size, attrs):
        return self.value


class Raising(Peripheral):
    """
    One region of 8-byte slots; read/write at slot n does ACTIONS[n]:
    raise an exception, return a bad value, or succeed.  Implemented in
    4-byte halves, so an 8-byte access ORs the results of two slots'
    halves (slot n covers offsets 8n and 8n + 4).
    """

    ACTIONS = [
        ('ok', None),
        ('raise', PeripheralBusError()),
        ('raise', PeripheralDecodeError()),
        ('raise', PeripheralAccessDenied()),
        ('raise', PeripheralAccessError(result=0)),
        ('raise', PeripheralAccessError(result=6)),
        ('raise', PeripheralAccessError(result=99)),
        ('raise', PeripheralAccessError(result='x')),
        ('raise', PeripheralAccessError(result=True)),
        ('raise', ValueError('model bug')),
        ('raise', SystemExit('not an Exception')),
        ('return', 'not an int'),
        ('return', None),
        ('return', True),
        ('return', -1),
        ('return', 1 << 70),
    ]

    REGIONS = (MMIORegion('err', 8 * len(ACTIONS), valid=AccessSize(4, 8),
                          impl=AccessSize(4, 4)),)

    def reset(self, kind):
        pass

    def _act(self, offset):
        kind, arg = self.ACTIONS[offset // 8]
        if kind == 'raise':
            raise arg
        if kind == 'return':
            return arg
        return 0x5a5a5a5a

    def read(self, region, offset, size, attrs):
        return self._act(offset)

    def write(self, region, offset, value, size, attrs):
        self._act(offset)


class Split(Peripheral):
    """
    One region implemented in 4-byte halves: the low half (offset 0)
    raises PeripheralBusError, the high half (offset 4)
    PeripheralAccessDenied, so the 8-byte access ORs them.
    """

    REGIONS = (MMIORegion('split', 0x8, valid=AccessSize(8, 8),
                          impl=AccessSize(4, 4)),)

    def reset(self, kind):
        pass

    def read(self, region, offset, size, attrs):
        if offset == 0:
            raise PeripheralBusError()
        raise PeripheralAccessDenied()


class Default(Peripheral):
    """The base class's read and write: decode errors."""

    REGIONS = (MMIORegion('d', 0x10, valid=AccessSize(4, 4)),)

    def reset(self, kind):
        pass


class NoReset(Peripheral):
    REGIONS = (MMIORegion('n', 0x10),)


class Many(Peripheral):
    """count regions of 0x100 bytes."""

    def __init__(self, count):
        self.REGIONS = tuple(MMIORegion(f'r{i}', 0x100)
                             for i in range(count))

    def reset(self, kind):
        pass

    def read(self, region, offset, size, attrs):
        return region


class Life(Peripheral):
    """
    The lifecycle (U28): realize, reset and unrealize are appended to
    log (a list the test keeps, so it outlives the instance) as
    [tag, callback(, reset kind name)].  The callbacks named in fail
    raise.  A read returns the value, which realize and reset set to
    tag; a write sets it.  A failing realize rolls its change back
    before it raises.  on_unrealize, if given, is called inside
    unrealize (a re-entry test).
    """

    REGIONS = (MMIORegion('life', 0x10, valid=AccessSize(4, 4),
                          impl=AccessSize(4, 4)),)

    def __init__(self, log, tag=0, fail=(), on_unrealize=None):
        self.log = log
        self.tag = tag
        self.fail = set(fail)
        self.value = None
        self.on_unrealize = on_unrealize

    def realize(self):
        self.log.append([self.tag, 'realize'])
        self.value = self.tag
        if 'realize' in self.fail:
            self.value = None
            raise RuntimeError(f'injected realize failure {self.tag}')

    def reset(self, kind):
        self.log.append([self.tag, 'reset', kind.name])
        if 'reset' in self.fail:
            raise ValueError(f'injected reset failure {self.tag}')
        self.value = self.tag

    def unrealize(self):
        self.log.append([self.tag, 'unrealize'])
        if self.on_unrealize is not None:
            self.on_unrealize()
        if 'unrealize' in self.fail:
            raise KeyError(f'injected unrealize failure {self.tag}')

    def read(self, region, offset, size, attrs):
        if self.value is None:
            raise PeripheralBusError('not realized')
        return self.value

    def write(self, region, offset, value, size, attrs):
        self.value = value


class Probe(Peripheral):
    """
    The callback boundary (U29, U239): one region of four 32-bit
    registers.  Every callback appends [callback, *args] to calls, then
    runs probes[callback](self, *args) if the test set one; whatever it
    raises fails the callback.  A read returns the probe's value, or
    0x600d0000 + offset if it returns None.
    """

    REGIONS = (MMIORegion('probe', 0x10, valid=AccessSize(4, 4),
                          impl=AccessSize(4, 4)),)

    def __init__(self, probes=None):
        self.probes = dict(probes or {})
        self.calls = []

    def _probe(self, name, *args):
        self.calls.append([name, *args])
        fn = self.probes.get(name)
        return None if fn is None else fn(self, *args)

    def realize(self):
        self._probe('realize')

    def reset(self, kind):
        self._probe('reset')

    def unrealize(self):
        self._probe('unrealize')

    def read(self, region, offset, size, attrs):
        value = self._probe('read', offset)
        return 0x600d0000 + offset if value is None else value

    def write(self, region, offset, value, size, attrs):
        self._probe('write', offset, value)


class Count(Peripheral):
    """
    Counts its reads (SPIN_PROGRAM's target) and the threads they ran
    on; probe(self), if set, runs inside the first read.
    """

    REGIONS = (MMIORegion('count', 0x10, valid=AccessSize(4, 4),
                          impl=AccessSize(4, 4)),)

    def __init__(self, probe=None):
        self.reads = 0
        self.threads = set()
        self.probe = probe

    def reset(self, kind):
        pass

    def read(self, region, offset, size, attrs):
        self.reads += 1
        self.threads.add(threading.get_ident())
        if self.reads == 1 and self.probe is not None:
            self.probe(self)
        return self.reads


def life_specs():
    """The _peripheral_bind() specs of Life.REGIONS (raw binding tests)."""
    return [(r.name, r.size, r.endian.value, r.valid.min, r.valid.max,
             r.valid.unaligned, r.impl.min, r.impl.max, r.impl.unaligned)
            for r in Life.REGIONS]
