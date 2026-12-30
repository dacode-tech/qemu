#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# The STM32MP1 TrustZone gates (U371, D65/G6) and the reset re-drive of
# their deny lines (U361), on the C devices of hw/misc:
#
# - tzc400 (Arm TZC-400) in front of a DDR RAM that is mapped nowhere
#   else, its two filter ports in the system memory: the register
#   interface (ID and build configuration, secure-only access, region
#   0 fixed bounds), the gate keeper (closed at reset: a DECERR without
#   touching the DDR), the TF-A programming sequence (region 0 secure,
#   then non-secure and secure DDR regions), allowed and denied accesses
#   by security world and NSAID (attrs.requester_id), a denied access
#   that never reaches the DDR, the FAIL_* registers, overrun, overlap,
#   per-filter region enables, INT_CLEAR, ACTION (OKAY/DECERR response,
#   tzcint on a GPIO input of a Python peripheral), and a reset;
# - the guest: a Secure SVC program loads the DDR through the filter
#   (the IOMMU fast path into the TLB), revokes the secure access of
#   region 0 in the TZC and loads it again; the second load must see
#   the new configuration (the TLB was invalidated);
# - stm32mp1-etzpc: the RM0436 reset values and ID registers, the
#   write-secure rule (non-secure and unspecified writes are bus
#   errors), DECPROT and its lock, the three deny lists of one
#   peripheral on GPIO inputs of a Python peripheral, and a
#   pyqemu-attrs-gate (the fork's generic firewall) driven by the
#   ETZPC for I2C4 (DECPROT0[11:10], secure at reset), with the exact
#   per-direction mapping (U376): DECPROT 0b01 passes non-secure reads
#   and refuses non-secure writes;
# - U361: a system reset with the gate's line high before and after it.
#   The gate clears its deny inputs in its reset hold phase, the ETZPC
#   re-drives them in its exit phase, so non-secure accesses stay
#   blocked; a reset also restores the DECPROT reset value and releases
#   the locks, and re-drives a line that the reset changes.
# - U417, test_etzpc_profile: the "decprot0-reset" property (a board's
#   DECPROT0 reset profile): DECPROT0 reads it, the gate it drives is
#   open, a secure write still closes it, and a system reset re-applies
#   the profile and re-drives the line;
# - the unrealize of a mapped TZC and ETZPC (Device.destroy during the
#   construction), under the sanitizers of an ASan/UBSan build;
# - U376, test_gate_directions: the per-direction deny inputs of
#   pyqemu-attrs-gate driven by a Python peripheral (each direction and
#   world, or-ed with a world-only input, raz-wi with a direction
#   denied, a reset that clears them, after which the extension
#   re-drives the peripheral's lines (U388, as the ETZPC does));
# - U376, test_gate_migration: an ETZPC with an exact (per-direction)
#   and a world-only (strict) gate, migrated over QMP to a file and into
#   a destination whose reset drove the deny lines high: the gates'
#   levels are the source's after the load, with and without the
#   per-direction subsection in the stream; since U395 also a
#   pyqemu-attrs-iommu port, whose levels are always sent;
# - U395, test_iommu_directions / test_iommu_realize: pyqemu-attrs-iommu,
#   the IOMMU form of the gate in front of a RAM: its inputs (each
#   direction and world, or-ed with the world-only ones), the D72 rule
#   (an unspecified access is non-secure: a ROM loader reaches the RAM
#   only while the non-secure world may write it), the filter region's
#   counters, a reset that clears the levels and the re-drive (U388),
#   and the realize errors (size, downstream).  Guest execution from a
#   port is in test_stm32mp157c_secure.py (test_ram_port_guest).
# - D90, test_gpio_seccfgr: the TrustZone-aware stm32mp1-gpio (GPIOZ,
#   "secure-pins" 0xFF; RM0436 13.3.16, Table 83, 13.4.12): SECCFGR
#   resets to 0xFF and reads in both worlds, a non-secure SECCFGR write
#   is discarded, a secure one takes effect; the MODER..BRR bits of a
#   secure pin are RAZ/WI for non-secure (and unspecified) accesses,
#   never a bus error, the other bits open; "seccfgr-reset"; a reset
#   restores SECCFGR; a port without "secure-pins" keeps the old
#   behaviour (0x30 reserved, no security); test_gate_migration also
#   migrates a SECCFGR value (the "seccfgr" subsection).
#
# Why a pyqemu test and not a qtest: the behaviour under test depends on
# the transaction attributes (secure, NSAID in requester_id, user,
# debug), which qtest's memory commands cannot carry (they are always
# MEMTXATTRS_UNSPECIFIED), on an EL3 guest whose TLB caches the filter's
# translation, and on sysbus devices with a link to a downstream region
# made at construction, which "-M none -device" cannot build.  pyqemu
# builds that machine and issues accesses with explicit attributes.  For
# upstream submission of the hw/misc devices, a qtest (once a board maps
# them; secure-only and attribute cases need a guest or a qtest
# attribute extension) or a unit test is a follow-up.
#
# Machine.local() initializes QEMU in its process, once, so the machine
# scenario runs in a fresh child process that builds one machine,
# reports JSON and exits; this process never imports the extension.
# Run, with the build tree's pyvenv (on an ASan/UBSan build, with the
# environment of tests/pyqemu/meson.build):
#
#   <build>/pyvenv/bin/python3 tests/pyqemu/test_tz_gates.py \
#       --pkgdir <build>/pyqemu [--module qemu._qemu_arm]
#
# Without --pkgdir (or PYQEMU_PKGDIR) the machine scenario is skipped
# (exit 77).

import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import traceback

PKGDIR = os.environ.get('PYQEMU_PKGDIR')
MODULE = os.environ.get('PYQEMU_MODULE', 'qemu._qemu_arm')
TESTS = os.path.dirname(os.path.abspath(__file__))
SRCROOT = os.path.dirname(os.path.dirname(TESTS))

SANITIZER_REPORTS = ('ERROR: AddressSanitizer', 'ERROR: LeakSanitizer',
                     'runtime error:')


def _target():
    return MODULE.split('_qemu_', 1)[-1]


def _skip_reason():
    if not PKGDIR:
        return 'PYQEMU_PKGDIR (the <build>/pyqemu directory) is not set'
    if _target() != 'arm':
        return 'the scenario uses an AArch32 Arm CPU with EL3'
    return None


CHILD = r'''
import json, struct, sys
from pyqemu.board import *
target = sys.argv[1]
out = {}

CPU = 'cortex-a15-arm-cpu'
PSCI_CONDUIT_SMC = 1
TZC = 0x5c00_6000
ETZPC = 0x5c00_7000
DDR = 0xc000_0000          # TZC filter 0 port (the DDR base address)
DDR_F1 = 0xd000_0000       # TZC filter 1 port, the same DDR
DDR_SIZE = 0x4000
GATE = 0x4000_0000         # the I2C4 firewall, a pyqemu-attrs-gate
RESULT = 0x100             # in the RAM at 0
I2C4 = 5                   # DECPROT0[11:10], secure at reset
TIM2 = 16                  # DECPROT1[1:0], non-secure at reset

S = Attrs(secure=True)
NS = Attrs(secure=False)


def movw(rd, imm):
    return 0xe3000000 | ((imm >> 12) & 0xf) << 16 | rd << 12 | imm & 0xfff


def movt(rd, imm):
    return 0xe3400000 | ((imm >> 12) & 0xf) << 16 | rd << 12 | imm & 0xfff


# Secure SVC after reset (has_el3, MMU off): load the DDR through
# filter 0, revoke region 0's secure access (TZC REGION_ATTRIBUTES0 =
# 0, ACTION 0: a denied read is RAZ with OKAY), load it again, store
# both loads at RESULT, PSCI SYSTEM_OFF.
PROGRAM = struct.pack('<17I',
    movw(1, TZC & 0xffff), movt(1, TZC >> 16),
    movw(2, DDR & 0xffff), movt(2, DDR >> 16),
    0xe5923000,                         # ldr r3, [r2]
    movw(4, 0),
    0xe5814110,                         # str r4, [r1, #0x110]
    0xe5925000,                         # ldr r5, [r2]
    movw(6, RESULT), movt(6, 0),
    0xe5863000,                         # str r3, [r6]
    0xe5865004,                         # str r5, [r6, #4]
    movw(0, 0x0008), movt(0, 0x8400),   # r0 = PSCI SYSTEM_OFF
    0xe1600070,                         # smc #0
    0xeafffffe,                         # b .
    0)


class Probe(Peripheral):
    """The protected peripheral behind the gate: reads 0x5a00 | offset."""

    REGIONS = (MMIORegion('regs', 0x100, valid=AccessSize(4, 4),
                          impl=AccessSize(4, 4)),)

    def __init__(self):
        self.writes = []

    def realize(self):
        pass

    def reset(self, kind):
        pass

    def unrealize(self):
        pass

    def read(self, region, offset, size, attrs):
        return 0x5a00 | offset

    def write(self, region, offset, value, size, attrs):
        self.writes.append([offset, value, bool(attrs.secure)])


class Lines(Peripheral):
    """GPIO inputs only: 0 tzcint, 1..3 the ETZPC lists of TIM2."""

    REGIONS = (MMIORegion('regs', 0x4, valid=AccessSize(4, 4),
                          impl=AccessSize(4, 4)),)
    GPIO_INPUTS = 4

    def realize(self):
        pass

    def reset(self, kind):
        pass

    def unrealize(self):
        pass

    def read(self, region, offset, size, attrs):
        return 0

    def write(self, region, offset, value, size, attrs):
        pass

    def levels(self):
        return [int(self.handle.input_level(n)) for n in range(4)]


keep = {}


def build(m):
    m.add_cpu(CPU, has_el3=True, **{'psci-conduit': PSCI_CONDUIT_SMC})
    m.add_ram('sram', 0, 0x1_0000)
    m.memory.write(0, PROGRAM)
    # the DDR, reachable only through the TZC (and the view for checks)
    ddrbus = m.add_view('ddrbus', base=None)
    ddr = m.add_ram('ddr', 0, DDR_SIZE, container=ddrbus)
    tzc = Device('tzc400', downstream=ddr, **{'base-address': DDR})
    m.attach(tzc, name='tzc')
    tzc.mmio[0].map(TZC)
    tzc.mmio[1].map(DDR)
    tzc.mmio[2].map(DDR_F1)
    lines = Lines()
    ldev = m.add_peripheral(lines, name='lines', base=0x4800_0000)
    tzc.irq_out[0].connect(ldev.gpio_in(0))
    # the ETZPC, its I2C4 lines driving the gate in front of the probe
    etzpc = Device('stm32mp1-etzpc')
    m.attach(etzpc, name='etzpc')
    etzpc.mmio[0].map(ETZPC)
    perbus = m.add_view('perbus', base=None)
    probe = Probe()
    m.add_peripheral(probe, name='i2c4', base=0, container=perbus)
    gate = Device('pyqemu-attrs-gate', downstream=perbus, size=0x100)
    m.attach(gate, name='i2c4_gate')
    gate.mmio[0].map(GATE)
    # U376: the exact mapping, deny-secure on the gate's world-only
    # input 0 (both directions), the non-secure lists on its named
    # per-direction inputs
    etzpc._connect_gpio_out(I2C4, 'deny-secure', gate.gpio_in(0))
    for name in ('deny-nonsecure-read', 'deny-nonsecure-write'):
        etzpc._connect_gpio_out(I2C4, name, gate.gpio_in(0, name))
    for n, name in enumerate(('deny-secure', 'deny-nonsecure-read',
                              'deny-nonsecure-write'), 1):
        etzpc._connect_gpio_out(TIM2, name, ldev.gpio_in(n))
    # unrealize/finalize of mapped instances (the AddressSpaces of a
    # TZC, the GPIO lists of an ETZPC)
    extra = Device('tzc400', downstream=ddr, **{'base-address': DDR})
    m.attach(extra, name='tzc_extra')
    extra.mmio[0].map(0x5d00_0000)
    extra.mmio[1].map(0xe000_0000)
    extra.destroy()
    extra = Device('stm32mp1-etzpc')
    m.attach(extra, name='etzpc_extra')
    extra.mmio[0].map(0x5d00_1000)
    extra.destroy()
    keep.update(ddrbus=ddrbus, tzc=tzc, lines=lines, etzpc=etzpc,
                gate=gate, probe=probe)


m = Machine.local(target, build)
ext = m._ext
ddrbus, lines, gate, probe = (keep['ddrbus'], keep['lines'], keep['gate'],
                              keep['probe'])


def rd(addr, attrs=S):
    try:
        return int.from_bytes(m.memory.read(addr, 4, attrs=attrs), 'little')
    except ext.MemoryAccessError as e:
        return ['err', e.result]


def wr(addr, value, attrs=S):
    try:
        m.memory.write(addr, value.to_bytes(4, 'little'), attrs=attrs)
        return 'ok'
    except ext.MemoryAccessError as e:
        return ['err', e.result]


def ddr(off):
    return int.from_bytes(ddrbus.read(off, 4), 'little')


def treg(off, value=None, attrs=S):
    if value is None:
        return rd(TZC + off, attrs)
    return wr(TZC + off, value, attrs)


def ereg(off, value=None, attrs=S):
    if value is None:
        return rd(ETZPC + off, attrs)
    return wr(ETZPC + off, value, attrs)


def fail(f):
    return [treg(0x20 + 0x10 * f), treg(0x24 + 0x10 * f),
            treg(0x28 + 0x10 * f), treg(0x2c + 0x10 * f)]


def region(r, base, top, attr, ids):
    o = 0x100 + 0x20 * r
    return [treg(o, base), treg(o + 8, top), treg(o + 0x10, attr),
            treg(o + 0x14, ids)]


t = {}
# --- TZC-400: identity, reset values, secure-only registers ---
t['ids'] = [treg(0x000), treg(0xfe0), treg(0xfe4), treg(0xfe8),
            treg(0xfd0), treg(0xff0), treg(0xffc)]
t['reset'] = [treg(0x004), treg(0x008), treg(0x010), treg(0x100),
              treg(0x108), treg(0x110), treg(0x114), treg(0x128),
              lines.levels()[0]]
t['ns_regs'] = [treg(0x000, attrs=NS), treg(0x004, 3, attrs=NS),
                treg(0x004), treg(0x000, attrs=None)]


def rdn(addr, n, attrs=S):
    try:
        return int.from_bytes(m.memory.read(addr, n, attrs=attrs), 'little')
    except ext.MemoryAccessError as e:
        return ['err', e.result]


def wrn(addr, value, n, attrs=S):
    try:
        m.memory.write(addr, value.to_bytes(n, 'little'), attrs=attrs)
        return 'ok'
    except ext.MemoryAccessError as e:
        return ['err', e.result]


# U472: OP-TEE reads the component ID by bytes (tzc_read_component_id)
t['narrow'] = [rdn(TZC + 0xff0, 1), rdn(TZC + 0xff4, 1),
               rdn(TZC + 0xff8, 1), rdn(TZC + 0xffc, 1),
               rdn(TZC + 0x001, 1), rdn(TZC + 0x002, 2),
               rdn(TZC + 0xff0, 1, NS), wrn(TZC + 0x004, 1, 1),
               treg(0x004), rdn(TZC + 0x001, 2)]
t['r0_fixed'] = [treg(0x100, 0x1000), treg(0x108, 0x2fff), treg(0x100),
                 treg(0x108), treg(0x110, 0xc0000000), treg(0x110)]
ddrbus.write(0, (0x11223344).to_bytes(4, 'little'))
# gate keeper closed: DECERR, the DDR untouched, nothing recorded
t['closed'] = [rd(DDR), wr(DDR, 0xdead), ddr(0), treg(0x010)]
# TF-A early setup: region 0 secure RW, ACTION ERR, open both filters
t['open'] = [treg(0x004, 1), treg(0x008, 3), treg(0x008)]
t['secure'] = [rd(DDR), wr(DDR + 4, 0xcafe), ddr(4), rd(DDR_F1 + 4)]
NSU = Attrs(secure=False, user=True, requester_id=0xfaa3)
t['ns_denied'] = [rd(DDR + 8, NS), wr(DDR + 4, 0xbad, NSU), ddr(4),
                  treg(0x010), fail(0), lines.levels()[0]]
t['clear'] = [treg(0x014, 1), treg(0x010)]
t['ns_write'] = [wr(DDR + 0x10, 0xbad, NSU), ddr(0x10), treg(0x010),
                 fail(0)]
treg(0x014, 1)
# TF-A final setup: region 0 no access; region 1 non-secure for all
# NSAIDs on both filters; region 2 secure; ACTION INT (OKAY + tzcint)
t['final'] = [treg(0x110, 0), treg(0x114, 0),
              region(1, DDR, DDR + 0x1fff, 0x3, 0xffffffff),
              region(2, DDR + 0x2000, DDR + 0x3fff, 0xc0000003, 0),
              treg(0x004, 2), treg(0x120), treg(0x128), treg(0x130)]
ddrbus.write(0x2000, (0x5ec0).to_bytes(4, 'little'))
t['ns_region'] = [wr(DDR + 0x20, 0x1234, NS), rd(DDR + 0x20, NS),
                  ddr(0x20), rd(DDR_F1 + 0x20, NS), treg(0x010)]
t['ns_to_secure'] = [rd(DDR + 0x2000, NS), wr(DDR + 0x2000, 1, NS),
                     ddr(0x2000), treg(0x010), lines.levels()[0],
                     fail(0)[0]]
t['s_to_ns'] = [rd(DDR_F1 + 0x20), treg(0x010), fail(1)]
t['clear_irq'] = [treg(0x014, 3), treg(0x010), lines.levels()[0],
                  rd(DDR + 0x2000)]
# NSAID: region 1 read for NSAID 3 only, write for none; region 1 off
# filter 1 (region 0 there: no access)
treg(0x134, 1 << 3)
treg(0x130, 0x1)
N3, N2 = Attrs(requester_id=3), Attrs(requester_id=2)
t['nsaid'] = [rd(DDR + 0x20, N3), rd(DDR + 0x20, N2), treg(0x010),
              treg(0x014, 1), wr(DDR + 0x20, 7, N3), ddr(0x20),
              treg(0x010), treg(0x014, 1), rd(DDR_F1 + 0x20, N3),
              treg(0x010), treg(0x014, 3)]
# overlap: region 3 over region 1 on filter 0 only; ACTION ERR+INT
treg(0x130, 0x3)
treg(0x134, 0xffffffff)
t['overlap'] = [region(3, DDR + 0x1000, DDR + 0x1fff, 0x1, 0xffffffff),
                treg(0x004, 3), rd(DDR + 0x1000, NS), treg(0x010),
                lines.levels()[0], rd(DDR_F1 + 0x1000, NS), treg(0x010),
                rd(DDR + 0x0ffc, NS)]
# an access straddling two granules, the second one secure-only (region
# 2): the IOMMU splits it at the granule, the second half fails
treg(0x014, 3)
treg(0x170, 0)                    # region 3 off
t['straddle'] = [rd(DDR + 0x1ffe, NS), treg(0x010), fail(0)[0]]
treg(0x014, 3)

# a debugger access is refused without a trace (no FAIL_*, no tzcint)
DBG = Attrs(secure=False, debug=True)
t['debug'] = [rd(DDR + 0x2000, DBG), treg(0x010), lines.levels()[0]]
treg(0x014, 3)

# --- ETZPC ---
t['etzpc_reset'] = [ereg(0x000), ereg(0x004)] + \
    [ereg(0x010 + 4 * x) for x in range(6)] + \
    [ereg(0x030 + 4 * x) for x in range(3)] + \
    [ereg(0x3f0), ereg(0x3f4), ereg(0x3f8), ereg(0x3fc)]
# narrow reads (TF-A/OP-TEE read VERR by byte), word-only writes
t['etzpc_narrow'] = [rdn(ETZPC + 0x3f4, 1), rdn(ETZPC + 0x3f4, 1, NS),
                     rdn(ETZPC + 0x3f1, 1), rdn(ETZPC + 0x016, 2),
                     rdn(ETZPC + 0x3fe, 2), wrn(ETZPC + 0x010, 0xff, 1),
                     wrn(ETZPC + 0x010, 0xffff, 2), ereg(0x010)]
t['etzpc_ns'] = [ereg(0x010, attrs=NS), ereg(0x010, 0xffffffff, attrs=NS),
                 ereg(0x010, 0xffffffff, attrs=None), ereg(0x010)]
# I2C4 secure at reset: the gate blocks non-secure accesses
t['i2c4_reset'] = [rd(GATE + 4), rd(GATE + 4, NS), wr(GATE, 1, NS),
                   gate.props['blocked']]
ereg(0x010, 3 << 10)
t['i2c4_ns_rw'] = [rd(GATE + 4, NS), wr(GATE, 2, NS), ereg(0x010)]
ereg(0x010, 1 << 10)
t['i2c4_ns_r_s_w'] = [rd(GATE + 4, NS), wr(GATE, 3, NS), wr(GATE, 4)]
ereg(0x010, 2 << 10)
t['i2c4_mcu'] = [rd(GATE + 4), rd(GATE + 4, NS)]
ereg(0x010, 0)
t['i2c4_s_rw'] = [rd(GATE + 4), rd(GATE + 4, NS)]
# TIM2's three lists for each DECPROT value
t['tim2'] = [lines.levels()[1:]]
for v in (0, 1, 2, 3):
    ereg(0x014, 0xfffffffc | v)
    t['tim2'].append(lines.levels()[1:])
# lock I2C4 (and TZMA0): later writes are ignored silently
t['lock'] = [ereg(0x030, 1 << I2C4), ereg(0x010, 0xffffffff), ereg(0x010),
             ereg(0x000, 0x80000010), ereg(0x000, 0x5), ereg(0x000),
             ereg(0x030, 0), ereg(0x030), rd(GATE + 4, NS)]
t['writes'] = list(probe.writes)

# --- U361: a reset with the deny line high before and after ---
# (I2C4 secure: the gate's deny-nonsecure-read/-write inputs are high;
# TIM2 MCU isolated: its lines are high and the reset brings them low)
ereg(0x014, 0xfffffffe)
t['pre_reset'] = [rd(GATE + 4, NS), lines.levels()[1:],
                  gate.props['blocked']]
m.reset()
t['post_reset'] = [rd(GATE + 4, NS), rd(GATE + 4), wr(GATE, 9, NS),
                   gate.props['blocked'], ereg(0x010), ereg(0x030),
                   ereg(0x000), lines.levels()]
t['tzc_post_reset'] = [treg(0x004), treg(0x008), treg(0x010),
                       treg(0x110), treg(0x130), rd(DDR), ddr(0)]

# --- the guest: the TLB sees a TZC reconfiguration ---
ddrbus.write(0, (0x600dc0de).to_bytes(4, 'little'))
treg(0x110, 0xc0000000)
treg(0x008, 3)
t['status'] = m.run()
t['guest'] = [int.from_bytes(m.memory.read(RESULT, 4), 'little'),
              int.from_bytes(m.memory.read(RESULT + 4, 4), 'little'),
              treg(0x010), treg(0x110), treg(0x20), treg(0x28) >> 20]
out['t'] = t
m.close()
print(json.dumps(out))
'''


def run_child(timeout=180, script=None):
    env = dict(os.environ)
    env['PYTHONPATH'] = os.pathsep.join([PKGDIR, SRCROOT, TESTS])
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    proc = subprocess.run([sys.executable, '-c', script or CHILD, _target()],
                          env=env, cwd=PKGDIR, check=False,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, timeout=timeout)
    assert proc.returncode == 0, (
        f'child exited with {proc.returncode}:\n{proc.stderr}')
    assert not any(r in proc.stderr for r in SANITIZER_REPORTS), (
        f'a sanitizer reported an error:\n{proc.stderr}')
    return json.loads(proc.stdout.splitlines()[-1])


ERR = ['err', 1]        # MEMTX_ERROR: a firewall's bus error (SLVERR)
DECERR = ['err', 2]     # MEMTX_DECODE_ERROR: the TZC's DECERR
DDR = 0xc000_0000


def check(t):
    # BUILD_CONFIG (2 filters, 32-bit, 9 regions), PID0-2, PID4, CIDs
    assert t['ids'] == [0x01001f08, 0x60, 0xb4, 0x2b, 0x04, 0x0d, 0xb1], t
    # ACTION, GATE_KEEPER, INT_STATUS 0; region 0 0..4G, no access on
    # both filters; region 1 TOP_LOW 0xfff; tzcint low
    assert t['reset'] == [0, 0, 0, 0, 0xffffffff, 3, 0, 0xfff, 0], t
    # non-secure (and unspecified) register accesses: bus errors
    assert t['ns_regs'] == [ERR, ERR, 0, ERR], t
    # byte/halfword reads return the lanes of the word (CID0..3,
    # BUILD_CONFIG bytes 1 and 2..3); non-secure still a bus error; a
    # byte write is a DECERR and leaves ACTION 0.  A misaligned halfword
    # read (offset 1) never reaches the device as one access: the ops
    # are not valid.unaligned, so the memory core splits it into two
    # byte reads (BUILD_CONFIG bytes 1 and 2: 0x001f), which the model
    # answers lane by lane
    assert t['narrow'] == [0x0d, 0xf0, 0x05, 0xb1, 0x1f, 0x0100, ERR,
                           DECERR, 0, 0x001f], t
    # region 0 bounds are fixed, its filter enables read as all
    assert t['r0_fixed'] == ['ok', 'ok', 0, 0xffffffff, 'ok',
                             0xc0000003], t
    assert t['closed'] == [DECERR, DECERR, 0x11223344, 0], t
    assert t['open'] == ['ok', 'ok', 0x00030003], t
    # secure access on both filters, reaching the DDR
    assert t['secure'] == [0x11223344, 'ok', 0xcafe, 0xcafe], t
    # non-secure: DECERR (ACTION ERR), the write never reaches the DDR;
    # status + overrun of filter 0; FAIL_* of the first failure (a
    # privileged non-secure read at DDR + 8, FAIL_ID 0); tzcint low
    assert t['ns_denied'] == [DECERR, DECERR, 0xcafe, 0x101,
                              [DDR + 8, 0, 0x00200000 | 0x00100000, 0],
                              0], t
    assert t['clear'] == ['ok', 0], t
    # an unprivileged non-secure write: DIRECTION, NON_SECURE, FAIL_ID
    assert t['ns_write'] == [DECERR, 0, 1,
                             [DDR + 0x10, 0, 0x01200000, 0x2a3]], t
    # FAIL_ID keeps ID[10:0] of requester_id 0xfaa3
    assert t['final'] == ['ok', 'ok', ['ok'] * 4, ['ok'] * 4, 'ok',
                          DDR, DDR + 0x1fff, 0x3], t
    assert t['ns_region'] == ['ok', 0x1234, 0x1234, 0x1234, 0], t
    # ACTION INT: OKAY, reads zero, writes dropped, tzcint high
    assert t['ns_to_secure'] == [0, 'ok', 0x5ec0, 0x101, 1,
                                 DDR + 0x2000], t
    # region 1 has no secure access: filter 1 fails, FAIL_CONTROL secure
    assert t['s_to_ns'] == [0, 0x103, [DDR + 0x20, 0, 0x00100000, 0]], t
    assert t['clear_irq'] == ['ok', 0, 0, 0x5ec0], t
    assert t['nsaid'] == [0x1234, 0, 1, 'ok', 'ok', 0x1234, 1, 'ok', 0,
                          2, 'ok'], t
    # overlap of regions 1 and 3 on filter 0: DECERR + overlap + tzcint;
    # filter 1 does not see region 3; outside region 3 no overlap
    assert t['overlap'] == [['ok'] * 4, 'ok', DECERR, 0x10001, 1, 0,
                            0x10001, 0], t
    # the second granule of the access is region 2 (secure only)
    assert t['straddle'] == [DECERR, 1, DDR + 0x2000], t
    # region 2 secure-only, ACTION ERR+INT: DECERR, nothing recorded
    assert t['debug'] == [DECERR, 0, 0], t
    assert t['etzpc_reset'] == [0x3ff, 0x3ff, 0] + [0xffffffff] * 5 + \
        [0, 0, 0, 0x00006002, 0x20, 0x00100061, 0xa3c5dd01], t
    # byte VERR (secure and non-secure), byte HWCFGR[15:8], halfwords;
    # narrow writes refused by the access check, DECPROT0 unchanged
    assert t['etzpc_narrow'] == [0x20, 0x20, 0x60, 0xffff, 0xa3c5, DECERR,
                                 DECERR, 0], t
    assert t['etzpc_ns'] == [0, ERR, ERR, 0], t
    assert t['i2c4_reset'] == [0x5a04, ERR, ERR, 2], t
    assert t['i2c4_ns_rw'] == [0x5a04, 'ok', 3 << 10], t
    # DECPROT 0b01 (read non-secure, write secure): non-secure reads
    # pass, non-secure writes are refused, secure writes pass
    assert t['i2c4_ns_r_s_w'] == [0x5a04, ERR, 'ok'], t
    assert t['i2c4_mcu'] == [ERR, ERR], t
    assert t['i2c4_s_rw'] == [0x5a04, ERR], t
    # [deny-secure, deny-nonsecure-read, deny-nonsecure-write]
    assert t['tim2'] == [[0, 0, 0], [0, 1, 1], [0, 0, 1], [1, 1, 1],
                         [0, 0, 0]], t
    assert t['lock'] == ['ok', 'ok', 0xfffff3ff, 'ok', 'ok', 0x80000010,
                         'ok', 1 << 5, ERR], t
    assert t['writes'] == [[0, 2, False], [0, 4, True]], t
    assert t['pre_reset'] == [ERR, [1, 1, 1], 8], t
    # U361: still blocked after the reset (re-driven), secure allowed;
    # DECPROT0, the lock and TZMA0 back to their reset values; TIM2's
    # lines re-driven low; tzcint low
    assert t['post_reset'] == [ERR, 0x5a04, ERR, 10, 0, 0, 0x3ff,
                               [0, 0, 0, 0]], t
    # the TZC back to reset: gate keeper closed, the DDR kept
    assert t['tzc_post_reset'] == [0, 0, 0, 3, 0, DECERR, 0x11223344], t
    assert t['status'] == 0, t
    # first load through the fast path, second one after the TZC change
    # sees a refused secure read (RAZ, OKAY), recorded as such
    assert t['guest'] == [0x600dc0de, 0, 1, 3, DDR, 1], t


def test_tz_gates():
    """U371/U361: TZC-400 and ETZPC gates, faults, and reset re-drive."""
    check(run_child()['t'])


test_tz_gates.machine = True


# --- U417: the ETZPC "decprot0-reset" reset profile ----------------------

PROFILE_CHILD = r'''
import json, sys
from pyqemu.board import *
target = sys.argv[1]
out = {}

ETZPC, GATE = 0x5c00_7000, 0x4000_0000
I2C4 = 5                   # DECPROT0[11:10]
OPEN = 3 << 2 * I2C4       # only I2C4 non-secure read/write at reset
S, NS = Attrs(secure=True), Attrs(secure=False)
keep = {}


def build(m):
    m.add_cpu('cortex-a15-arm-cpu', has_el3=True,
              **{'start-powered-off': True})
    m.add_ram('sram', 0, 0x1_0000)
    etzpc = Device('stm32mp1-etzpc', **{'decprot0-reset': OPEN})
    m.attach(etzpc, name='etzpc')
    etzpc.mmio[0].map(ETZPC)
    bus = m.add_view('bus', base=None)
    m.add_ram('ram', 0, 0x1000, container=bus)
    gate = Device('pyqemu-attrs-gate', downstream=bus, size=0x100)
    m.attach(gate, name='gate')
    gate.mmio[0].map(GATE)
    etzpc._connect_gpio_out(I2C4, 'deny-secure', gate.gpio_in(0))
    for name in ('deny-nonsecure-read', 'deny-nonsecure-write'):
        etzpc._connect_gpio_out(I2C4, name, gate.gpio_in(0, name))
    keep.update(etzpc=etzpc)


m = Machine.local(target, build)
ext = m._ext


def rd(addr, attrs=S):
    try:
        return int.from_bytes(m.memory.read(addr, 4, attrs=attrs), 'little')
    except ext.MemoryAccessError as e:
        return ['err', e.result]


def wr(addr, value, attrs=S):
    try:
        m.memory.write(addr, value.to_bytes(4, 'little'), attrs=attrs)
        return 'ok'
    except ext.MemoryAccessError as e:
        return ['err', e.result]


p = {}
wr(GATE, 0x1234_5678)
p['prop'] = keep['etzpc'].props['decprot0-reset']
# the profile: DECPROT0 reads it in both worlds, the gate is open
p['reset'] = [rd(ETZPC + 0x10), rd(ETZPC + 0x10, NS), rd(ETZPC + 0x14),
              rd(ETZPC + 0x30), rd(ETZPC), rd(GATE, NS),
              wr(GATE + 4, 1, NS)]
# still write-secure; a secure write closes the index
p['closed'] = [wr(ETZPC + 0x10, 0xffffffff, NS), wr(ETZPC + 0x10, 0),
               rd(ETZPC + 0x10), rd(GATE, NS), rd(GATE)]
# a system reset re-applies the profile and re-drives the lines
m.reset()
p['after_reset'] = [rd(ETZPC + 0x10), rd(GATE, NS), wr(GATE + 4, 2, NS)]
out['p'] = p
keep.clear()
m.close()
print(json.dumps(out))
'''


def test_etzpc_profile():
    """U417: the decprot0-reset profile of stm32mp1-etzpc, over a reset."""
    p = run_child(script=PROFILE_CHILD)['p']
    err = ['err', 1]
    assert p['prop'] == 3 << 10, p
    assert p['reset'] == [3 << 10, 3 << 10, 0xffffffff, 0, 0x3ff,
                          0x1234_5678, 'ok'], p
    assert p['closed'] == [err, 'ok', 0, err, 0x1234_5678], p
    assert p['after_reset'] == [3 << 10, 0x1234_5678, 'ok'], p


test_etzpc_profile.machine = True


# --- D90: the TrustZone-aware GPIO port (GPIOZ SECCFGR) ------------------

GPIO_CHILD = r'''
import json, sys
from pyqemu.board import *
target = sys.argv[1]

GZ, GD, GA = 0x5400_4000, 0x5400_5000, 0x5000_2000
S, NS = Attrs(secure=True), Attrs(secure=False)


def build(m):
    m.add_cpu('cortex-a15-arm-cpu', has_el3=True,
              **{'start-powered-off': True})
    m.add_ram('sram', 0, 0x1_0000)
    # GPIOZ: RM0436 SEC0..7, SECCFGR reset 0xFF (every pin secure)
    gz = Device('stm32mp1-gpio', name='GPIOZ', **{'secure-pins': 0xFF})
    m.attach(gz, name='gz')
    gz.mmio[0].map(GZ)
    # a GPIOZ whose SECCFGR resets to 0 (the direct-boot profile)
    gd = Device('stm32mp1-gpio', name='GPIOD0',
                **{'secure-pins': 0xFF, 'seccfgr-reset': 0})
    m.attach(gd, name='gd')
    gd.mmio[0].map(GD)
    # a port that is not TrustZone-aware (GPIOA)
    ga = Device('stm32mp1-gpio', name='GPIOA')
    m.attach(ga, name='ga')
    ga.mmio[0].map(GA)


m = Machine.local(target, build)
ext = m._ext


def rd(addr, attrs=S):
    try:
        return int.from_bytes(m.memory.read(addr, 4, attrs=attrs), 'little')
    except ext.MemoryAccessError as e:
        return ['err', e.result]


def wr(addr, value, attrs=S):
    try:
        m.memory.write(addr, value.to_bytes(4, 'little'), attrs=attrs)
        return 'ok'
    except ext.MemoryAccessError as e:
        return ['err', e.result]


def regs(base, attrs):
    # MODER, OTYPER, OSPEEDR, PUPDR, IDR, ODR, LCKR, AFRL, AFRH, SECCFGR
    return [rd(base + off, attrs) for off in
            (0x00, 0x04, 0x08, 0x0C, 0x10, 0x14, 0x1C, 0x20, 0x24, 0x30)]


out = {}
out['reset'] = [regs(GZ, S), regs(GZ, NS), regs(GZ, None)]
# non-secure writes: SECCFGR discarded, the secure pins' bits kept
out['ns_w'] = [wr(GZ + 0x30, 0, NS), wr(GZ + 0x00, 0, NS),
               wr(GZ + 0x04, 0xFFFF, NS), wr(GZ + 0x08, 0xFFFF_FFFF, NS),
               wr(GZ + 0x0C, 0x5555_5555, NS), wr(GZ + 0x14, 0xFFFF, NS),
               wr(GZ + 0x1C, 0xFFFF, NS), wr(GZ + 0x20, 0x7777_7777, NS),
               wr(GZ + 0x24, 0x7777_7777, NS), wr(GZ + 0x10, 0xFFFF, NS)]
out['after_ns_w'] = regs(GZ, S)
# a secure SECCFGR write: pins 0..3 secure, 4..15 open
out['s_w'] = [wr(GZ + 0x30, 0xFFFF_FF0F, S), rd(GZ + 0x30, NS),
              wr(GZ + 0x14, 0, S), wr(GZ + 0x18, 0x000F, S),
              wr(GZ + 0x20, 0x1234_5678, S), wr(GZ + 0x00, 0xFFFF_FFFF, S)]
out['split'] = [regs(GZ, S), regs(GZ, NS)]
# BSRR/BRR from the non-secure world touch only the open pins
out['bsrr'] = [wr(GZ + 0x18, 0x00F0_00F0, NS), rd(GZ + 0x14, S),
               wr(GZ + 0x28, 0xFFFF, NS), rd(GZ + 0x14, S),
               wr(GZ + 0x18, 0xFFFF_0000, NS), rd(GZ + 0x14, S),
               wr(GZ + 0x28, 0x000F, S), rd(GZ + 0x14, S)]
# the direct-boot profile and the port that is not TrustZone-aware
out['open'] = [regs(GD, NS), wr(GD + 0x30, 0xFF, NS), rd(GD + 0x30),
               wr(GD + 0x30, 0xFF, S), rd(GD, NS)]
out['plain'] = [regs(GA, NS), wr(GA + 0x30, 0xFF, S), rd(GA + 0x30, S),
                wr(GA, 0, NS), rd(GA, NS)]
m.reset()
out['after_reset'] = [regs(GZ, NS), rd(GD + 0x30), rd(GZ, S)]
m.close()
print(json.dumps(out))
'''


def test_gpio_seccfgr():
    """D90: GPIOZ SECCFGR pin security of stm32mp1-gpio (RM0436 13.3.16)."""
    out = run_child(script=GPIO_CHILD)
    s_reset = [0xFFFF_FFFF, 0, 0, 0, 0, 0, 0, 0, 0, 0xFF]
    # non-secure (and unspecified): pins 0..7 RAZ, SECCFGR readable
    ns_reset = [0xFFFF_0000, 0, 0, 0, 0, 0, 0, 0, 0, 0xFF]
    assert out['reset'] == [s_reset, ns_reset, ns_reset], out['reset']
    # no non-secure write is a bus error; only pins 8..15 change
    assert out['ns_w'] == ['ok'] * 10, out['ns_w']
    # (IDR: pins 8..15 inputs pulled up by the non-secure PUPDR write)
    assert out['after_ns_w'] == [0x0000_FFFF, 0xFF00, 0xFFFF_0000,
                                 0x5555_0000, 0xFF00, 0xFF00, 0xFF00, 0,
                                 0x7777_7777, 0xFF], out['after_ns_w']
    # SECCFGR keeps only SEC0..7; ODR pins 0..3 set by the secure BSRR
    assert out['s_w'] == ['ok', 0x0F, 'ok', 'ok', 'ok', 'ok'], out['s_w']
    s_split, ns_split = out['split']
    assert s_split == [0xFFFF_FFFF, 0xFF00, 0xFFFF_0000, 0x5555_0000,
                       0xFF00, 0x000F, 0xFF00, 0x1234_5678, 0x7777_7777,
                       0x0F], s_split
    assert ns_split == [0xFFFF_FF00, 0xFF00, 0xFFFF_0000, 0x5555_0000,
                        0xFF00, 0, 0xFF00, 0x1234_0000, 0x7777_7777, 0x0F], \
        ns_split
    assert out['bsrr'] == ['ok', 0x00FF, 'ok', 0x000F, 'ok', 0x000F,
                           'ok', 0], out['bsrr']
    assert out['open'] == [[0xFFFF_FFFF, 0, 0, 0, 0, 0, 0, 0, 0, 0], 'ok',
                           0, 'ok', 0xFFFF_0000], out['open']
    assert out['plain'] == [[0xFFFF_FFFF] + [0] * 9, 'ok', 0, 'ok', 0], \
        out['plain']
    # a system reset: SECCFGR 0xFF again (and the GD profile 0)
    assert out['after_reset'] == [ns_reset, 0, 0xFFFF_FFFF], \
        out['after_reset']


test_gpio_seccfgr.machine = True


# --- U376: per-direction deny inputs, driven by a Python peripheral ------

DIR_CHILD = r'''
import json, sys
from pyqemu.board import *
target = sys.argv[1]
out = {}

GATE = 'pyqemu-attrs-gate'
GP, GR, DRV = 0x4000_0000, 0x4000_1000, 0x4800_0000
S, NS = Attrs(secure=True), Attrs(secure=False)
# the driver's IRQ outputs 0..3 drive gp's named per-direction inputs,
# 4 gp's world-only deny-nonsecure (unnamed 1), 5 gr's
# deny-nonsecure-write
DIR_INPUTS = ('deny-secure-read', 'deny-secure-write',
              'deny-nonsecure-read', 'deny-nonsecure-write')


class Driver(Peripheral):
    """IRQ outputs only; holds them across a reset."""

    REGIONS = (MMIORegion('regs', 0x4, valid=AccessSize(4, 4),
                          impl=AccessSize(4, 4)),)
    IRQ_OUTPUTS = 6

    def realize(self):
        pass

    def reset(self, kind):
        pass

    def unrealize(self):
        pass

    def read(self, region, offset, size, attrs):
        return 0

    def write(self, region, offset, value, size, attrs):
        pass


drv = Driver()
keep = {}


def build(m):
    m.add_cpu('cortex-a15-arm-cpu', has_el3=True,
              **{'start-powered-off': True})
    m.add_ram('sram', 0, 0x1_0000)
    bus = m.add_view('bus', base=None)
    m.add_ram('ram', 0, 0x1000, container=bus)
    d = m.add_peripheral(drv, name='drv', base=DRV)
    gp = Device(GATE, downstream=bus, size=0x100)
    m.attach(gp, name='gp')
    gp.mmio[0].map(GP)
    gr = Device(GATE, downstream=bus, size=0x100, **{'raz-wi': True})
    m.attach(gr, name='gr')
    gr.mmio[0].map(GR)
    for n, name in enumerate(DIR_INPUTS):
        d.irq_out[n].connect(gp.gpio_in(0, name))
    d.irq_out[4].connect(gp.gpio_in(1))
    d.irq_out[5].connect(gr.gpio_in(0, 'deny-nonsecure-write'))
    keep.update(d=d, gp=gp, gr=gr)


m = Machine.local(target, build)
ext = m._ext
gp, gr = keep['gp'], keep['gr']


def rd(addr, attrs):
    try:
        return int.from_bytes(m.memory.read(addr, 4, attrs=attrs), 'little')
    except ext.MemoryAccessError:
        return 'err'


def wr(addr, value, attrs):
    try:
        m.memory.write(addr, value.to_bytes(4, 'little'), attrs=attrs)
        return 'ok'
    except ext.MemoryAccessError:
        return 'err'


def drive(n, level):
    # committed after the driver's next callback
    drv.handle.set_irq(n, level)
    m.memory.read(DRV, 4)


def acc(base):
    # [S read, S write, NS read, NS write]
    return ['ok' if r != 'err' else r for r in
            (rd(base + 0x10, S), wr(base + 0x10, 0x31, S),
             rd(base + 0x10, NS), wr(base + 0x10, 0x32, NS))]


d = {}
d['idle'] = acc(GP) + [gp.props['blocked']]
drive(3, True)                                  # deny-nonsecure-write
d['ns_w'] = acc(GP) + [gp.props['blocked'], rd(GP + 0x10, S)]
drive(2, True)                                  # deny-nonsecure-read
d['ns_rw'] = acc(GP) + [gp.props['blocked']]
drive(3, False)
d['ns_r'] = acc(GP) + [gp.props['blocked']]
drive(2, False)
drive(1, True)                                  # deny-secure-write
d['s_w'] = acc(GP) + [gp.props['blocked']]
drive(1, False)
drive(0, True)                                  # deny-secure-read
d['s_r'] = acc(GP) + [gp.props['blocked']]
drive(0, False)
# the world-only input or-ed with a per-direction one
drive(4, True)
drive(3, True)
d['or_both'] = acc(GP)
drive(3, False)
d['or_world'] = acc(GP)
drive(3, True)
drive(4, False)
d['or_dir'] = acc(GP)
# raz-wi with only the non-secure write denied: the write is ignored
# with OK, the non-secure read passes
drive(5, True)
d['raz_wi'] = [wr(GR + 0x20, 0x77, S), wr(GR + 0x20, 0x99, NS),
               rd(GR + 0x20, NS), gr.props['blocked']]
drive(5, False)
# a reset clears the levels; the driver's committed level stays high
# and the extension drives it again after the hold phase (U388)
m.reset()
d['after_reset'] = acc(GP) + [
    ext._peripheral_irq_level(keep['d'].handle, 3)]
drive(3, False)
drive(3, True)
d['redriven'] = acc(GP)
drive(3, False)
d['released'] = acc(GP) + [gp.props['blocked'], gp.props['forwarded']]
out['d'] = d
keep.clear()
del gp, gr
m.close()
print(json.dumps(out))
'''


def test_gate_directions():
    """U376: the per-direction deny inputs of pyqemu-attrs-gate."""
    d = run_child(script=DIR_CHILD)['d']
    ok, err = 'ok', 'err'
    assert d['idle'] == [ok, ok, ok, ok, 0], d
    # non-secure reads pass, the non-secure write never reaches the
    # downstream (it keeps the secure write's value)
    assert d['ns_w'] == [ok, ok, ok, err, 1, 0x31], d
    assert d['ns_rw'] == [ok, ok, err, err, 3], d
    assert d['ns_r'] == [ok, ok, err, ok, 4], d
    assert d['s_w'] == [ok, err, ok, ok, 5], d
    assert d['s_r'] == [err, ok, ok, ok, 6], d
    assert d['or_both'] == [ok, ok, err, err], d
    assert d['or_world'] == [ok, ok, err, err], d
    assert d['or_dir'] == [ok, ok, ok, err], d
    assert d['raz_wi'] == [ok, ok, 0x77, 1], d
    assert d['after_reset'] == [ok, ok, ok, err, True], d
    assert d['redriven'] == [ok, ok, ok, err], d
    assert d['released'] == [ok, ok, ok, ok, 13, 36], d


test_gate_directions.machine = True


# --- U395: pyqemu-attrs-iommu, the IOMMU form of the gate ----------------

IOMMU_CHILD = r"""
import json, sys
from pyqemu.board import *
target = sys.argv[1]
out = {}

PORT = 'pyqemu-attrs-iommu'
GP, DRV = 0x4000_0000, 0x4800_0000
S, NS = Attrs(secure=True), Attrs(secure=False)
# the driver's IRQ outputs 0..3 drive the named per-direction inputs,
# 4 and 5 the world-only deny-secure and deny-nonsecure (unnamed 0, 1)
DIR_INPUTS = ('deny-secure-read', 'deny-secure-write',
              'deny-nonsecure-read', 'deny-nonsecure-write')


class Driver(Peripheral):
    # IRQ outputs only; holds them across a reset

    REGIONS = (MMIORegion('regs', 0x4, valid=AccessSize(4, 4),
                          impl=AccessSize(4, 4)),)
    IRQ_OUTPUTS = 6

    def realize(self):
        pass

    def reset(self, kind):
        pass

    def unrealize(self):
        pass

    def read(self, region, offset, size, attrs):
        return 0

    def write(self, region, offset, value, size, attrs):
        pass


drv = Driver()
keep = {}


def build(m):
    m.add_cpu('cortex-a15-arm-cpu', has_el3=True,
              **{'start-powered-off': True})
    m.add_ram('sram', 0, 0x1_0000)
    bus = m.add_view('bus', base=None)
    m.add_ram('ram', 0, 0x2000, container=bus)
    d = m.add_peripheral(drv, name='drv', base=DRV)
    gp = Device(PORT, downstream=bus, size=0x2000)
    m.attach(gp, name='gp')
    gp.mmio[0].map(GP)
    for n, name in enumerate(DIR_INPUTS):
        d.irq_out[n].connect(gp.gpio_in(0, name))
    d.irq_out[4].connect(gp.gpio_in(0))
    d.irq_out[5].connect(gp.gpio_in(1))
    keep.update(d=d, gp=gp)


m = Machine.local(target, build)
ext = m._ext
gp = keep['gp']


def rd(addr, attrs):
    try:
        return int.from_bytes(m.memory.read(addr, 4, attrs=attrs), 'little')
    except ext.MemoryAccessError:
        return 'err'


def wr(addr, value, attrs):
    try:
        m.memory.write(addr, value.to_bytes(4, 'little'), attrs=attrs)
        return 'ok'
    except ext.MemoryAccessError:
        return 'err'


def drive(n, level):
    # committed after the driver's next callback
    drv.handle.set_irq(n, level)
    m.memory.read(DRV, 4)


def acc(off=0x10):
    # [S read, S write, NS read, NS write]
    return ['ok' if r != 'err' else r for r in
            (rd(GP + off, S), wr(GP + off, 0x31, S),
             rd(GP + off, NS), wr(GP + off, 0x32, NS))]


def counters():
    return [gp.props['blocked'], gp.props['forwarded']]


d = {}
# all open: the fast path, nothing counted; the second page too
d['idle'] = acc() + acc(0x1ffc) + counters()
drive(3, True)                                  # deny-nonsecure-write
d['ns_w'] = acc() + [rd(GP + 0x10, S)] + counters()
# an unspecified access is non-secure: a loader write is skipped, an
# unspecified read passes, a plain write fails
m.memory.write_rom(GP + 0x20, (0x10ad).to_bytes(4, 'little'))
d['unspecified'] = [rd(GP + 0x20, S), rd(GP + 0x20, None),
                    wr(GP + 0x20, 1, None)]
drive(2, True)                                  # deny-nonsecure-read
d['ns_rw'] = acc() + counters()
drive(3, False)
d['ns_r'] = acc() + counters()
drive(2, False)
drive(1, True)                                  # deny-secure-write
d['s_w'] = acc() + counters()
drive(1, False)
drive(0, True)                                  # deny-secure-read
d['s_r'] = acc() + counters()
drive(0, False)
drive(4, True)                                  # deny-secure (both)
d['s'] = acc() + counters()
drive(4, False)
drive(5, True)                                  # deny-nonsecure (both)
d['ns'] = acc()
# or-ed with a per-direction one
drive(3, True)
drive(5, False)
d['or_dir'] = acc()
# open again: the loader reaches the RAM
drive(3, False)
m.memory.write_rom(GP + 0x20, (0x10ad).to_bytes(4, 'little'))
d['open'] = acc() + [rd(GP + 0x20, NS)]
# a reset clears the levels; the driver's committed level stays high
# and the extension drives it again after the hold phase (U388)
drive(5, True)
m.reset()
d['after_reset'] = acc() + [
    ext._peripheral_irq_level(keep['d'].handle, 5)]
drive(5, False)
d['released'] = acc() + [type(gp.props['blocked']).__name__]
out['d'] = d
keep.clear()
del gp
m.close()
print(json.dumps(out))
"""

IOMMU_BAD_CHILD = r"""
import json, sys
from pyqemu.board import *
target = sys.argv[1]
PROPS = %s


def build(m):
    m.add_cpu('cortex-a15-arm-cpu', has_el3=True,
              **{'start-powered-off': True})
    bus = m.add_view('bus', base=None)
    m.add_ram('ram', 0, 0x2000, container=bus)
    props = dict(PROPS)
    if props.pop('bus', False):
        props['downstream'] = bus
    p = Device('pyqemu-attrs-iommu', **props)
    m.attach(p, name='p')


try:
    m = Machine.local(target, build)
except Exception as e:  # pylint: disable=broad-except
    print(json.dumps(str(e)))
else:
    m.close()
    print(json.dumps(None))
"""


def test_iommu_directions():
    """U395: the deny inputs of pyqemu-attrs-iommu, its reset, D72."""
    d = run_child(script=IOMMU_CHILD)['d']
    ok, err = 'ok', 'err'
    assert d['idle'] == [ok] * 8 + [0, 0], d
    # the non-secure write is refused and never reaches the RAM; the
    # non-secure read goes through the filter region ([blocked,
    # forwarded] counters: the fast path is not counted)
    assert d['ns_w'] == [ok, ok, ok, err, 0x31, 1, 1], d
    # the loader's write is skipped (no RAM behind the filter region,
    # not counted), the unspecified read forwarded, the write refused
    assert d['unspecified'] == [0, 0, err], d
    assert d['ns_rw'] == [ok, ok, err, err, 4, 2], d
    assert d['ns_r'] == [ok, ok, err, ok, 5, 3], d
    assert d['s_w'] == [ok, err, ok, ok, 6, 4], d
    assert d['s_r'] == [err, ok, ok, ok, 7, 5], d
    assert d['s'] == [err, err, ok, ok, 9, 5], d
    assert d['ns'] == [ok, ok, err, err], d
    assert d['or_dir'] == [ok, ok, ok, err], d
    assert d['open'] == [ok, ok, ok, ok, 0x10ad], d
    assert d['after_reset'] == [ok, ok, err, err, True], d
    assert d['released'] == [ok, ok, ok, ok, 'int'], d


test_iommu_directions.machine = True


def test_iommu_realize():
    """U395: pyqemu-attrs-iommu refuses a bad size or no downstream."""
    for props, want in (({'bus': True, 'size': 0x1800}, 'multiple of 4 KiB'),
                        ({'bus': True, 'size': 0}, 'multiple of 4 KiB'),
                        ({'size': 0x1000}, 'downstream link')):
        e = run_child(script=IOMMU_BAD_CHILD % repr(props))
        assert e and 'pyqemu-attrs-iommu' in e and want in e, (props, e)


test_iommu_realize.machine = True


# --- U376: the gates' deny levels over a migration -----------------------

MIG_CHILD = r'''
import json, sys
from pyqemu.board import *
target, variant, qmp, decprot = sys.argv[1:5]

GATE = 'pyqemu-attrs-gate'
ETZPC = 0x5c00_7000
GE, GL = 0x4000_0000, 0x4000_1000
GP = 0x4000_2000            # a pyqemu-attrs-iommu port (U395)
GZ = 0x4000_3000            # a TrustZone-aware stm32mp1-gpio (D90)
I2C4, OTHER = 5, 6          # DECPROT0[11:10], [13:12]; secure at reset
RNG1 = 7                    # DECPROT0[15:14], the port's; secure at reset
S, NS = Attrs(secure=True), Attrs(secure=False)


def build(m):
    # a CPU that never runs guest code
    m.add_cpu('cortex-a15-arm-cpu', has_el3=True,
              **{'start-powered-off': True})
    m.add_ram('sram', 0, 0x1_0000)
    etzpc = Device('stm32mp1-etzpc')
    m.attach(etzpc, name='etzpc')
    etzpc.mmio[0].map(ETZPC)
    bus = m.add_view('bus', base=None)
    m.add_ram('ram', 0, 0x1000, container=bus)
    ge = Device(GATE, downstream=bus, size=0x100)
    m.attach(ge, name='ge')
    ge.mmio[0].map(GE)
    gl = Device(GATE, downstream=bus, size=0x100)
    m.attach(gl, name='gl')
    gl.mmio[0].map(GL)
    # ge: the exact per-direction mapping; gl: the world-only inputs
    # only (the strict wiring of a user of the first version)
    etzpc._connect_gpio_out(I2C4, 'deny-secure', ge.gpio_in(0))
    for name in ('deny-nonsecure-read', 'deny-nonsecure-write'):
        etzpc._connect_gpio_out(I2C4, name, ge.gpio_in(0, name))
    etzpc._connect_gpio_out(OTHER, 'deny-secure', gl.gpio_in(0))
    etzpc._connect_gpio_out(OTHER, 'deny-nonsecure-write', gl.gpio_in(1))
    # gp: an IOMMU port in front of a RAM of its own, the exact mapping
    pbus = m.add_view('pbus', base=None)
    m.add_ram('pram', 0, 0x1000, container=pbus)
    gp = Device('pyqemu-attrs-iommu', downstream=pbus, size=0x1000)
    m.attach(gp, name='gp')
    gp.mmio[0].map(GP)
    etzpc._connect_gpio_out(RNG1, 'deny-secure', gp.gpio_in(0))
    for name in ('deny-nonsecure-read', 'deny-nonsecure-write'):
        etzpc._connect_gpio_out(RNG1, name, gp.gpio_in(0, name))
    gz = Device('stm32mp1-gpio', name='GPIOZ', **{'secure-pins': 0xFF})
    m.attach(gz, name='gz')
    gz.mmio[0].map(GZ)


args = ['-qmp', f'unix:{qmp},server=on,wait=off']
if variant != 'source':
    args += ['-incoming', 'defer']
m = Machine._local(target, build, {}, args)


def ok(fn, *a, **kw):
    try:
        fn(*a, **kw)
        return 'ok'
    except m._ext.MemoryAccessError:
        return 'err'


def acc(base):
    # [S read, NS read, NS write]
    return [ok(m.memory.read, base, 4, attrs=S),
            ok(m.memory.read, base, 4, attrs=NS),
            ok(m.memory.write, base, bytes(4), attrs=NS)]


def state():
    return [acc(GE), acc(GL),
            int.from_bytes(m.memory.read(ETZPC + 0x10, 4, attrs=S),
                           'little'), acc(GP)]


def seccfgr():
    return int.from_bytes(m.memory.read(GZ + 0x30, 4, attrs=S), 'little')


if variant == 'source':
    m.memory.write(ETZPC + 0x10, int(decprot, 0).to_bytes(4, 'little'),
                   attrs=S)
    m.memory.write(GZ + 0x30, (0x5A).to_bytes(4, 'little'), attrs=S)
print(json.dumps({'phase': 'ready', 'state': state(), 'gz': seccfgr()}),
      flush=True)
# the main loop serves QMP: migrate (source) or migrate-incoming, quit
m.run()
after = state()
gz = seccfgr()
m.close()
print(json.dumps({'phase': 'done', 'state': after, 'gz': gz}), flush=True)
'''


class QMP:
    """A minimal QMP client over a unix socket (no extra dependency)."""

    def __init__(self, path, timeout=120):
        deadline = time.monotonic() + timeout
        while True:
            self.sock = socket.socket(socket.AF_UNIX)
            self.sock.settimeout(timeout)
            try:
                self.sock.connect(path)
                break
            except OSError:
                self.sock.close()
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.05)
        self.f = self.sock.makefile('rw')
        assert 'QMP' in json.loads(self.f.readline())
        self.cmd('qmp_capabilities')

    def cmd(self, name, **args):
        self.f.write(json.dumps({'execute': name, 'arguments': args}) +
                     '\n')
        self.f.flush()
        while True:
            line = self.f.readline()
            if not line:
                raise EOFError(f'QMP closed during {name}')
            msg = json.loads(line)
            if 'return' in msg:
                return msg['return']
            if 'error' in msg:
                raise RuntimeError(f"{name}: {msg['error']['desc']}")

    def wait_migration(self, timeout=120):
        deadline = time.monotonic() + timeout
        while True:
            info = self.cmd('query-migrate')
            if info.get('status') in ('completed', 'failed'):
                return info
            assert time.monotonic() < deadline, info
            time.sleep(0.05)

    def quit(self):
        try:
            self.cmd('quit')
        except (EOFError, OSError):
            pass
        self.sock.close()


class MigChild:
    """One machine of the migration test in a child process; stdout and
    stderr go to files (a long sanitizer report cannot block it)."""

    def __init__(self, variant, tmp, decprot='0', timeout=120):
        self.qmp = None
        self.qmp_path = os.path.join(tmp, f'{variant}.qmp')
        self.out_path = os.path.join(tmp, f'{variant}.out')
        self.err_path = os.path.join(tmp, f'{variant}.err')
        env = dict(os.environ)
        env['PYTHONPATH'] = os.pathsep.join([PKGDIR, SRCROOT, TESTS])
        env['PYTHONDONTWRITEBYTECODE'] = '1'
        with open(self.out_path, 'w', encoding='utf-8') as out, \
                open(self.err_path, 'w', encoding='utf-8') as err:
            # pylint: disable-next=consider-using-with
            self.proc = subprocess.Popen(
                [sys.executable, '-c', MIG_CHILD, _target(), variant,
                 self.qmp_path, decprot], env=env, cwd=PKGDIR,
                stdin=subprocess.DEVNULL, stdout=out, stderr=err)
        deadline = time.monotonic() + timeout
        while True:
            with open(self.out_path, encoding='utf-8') as f:
                text = f.read()
            if '\n' in text:
                break
            if self.proc.poll() is not None:
                raise AssertionError(f'child exited with '
                                     f'{self.proc.returncode}:\n'
                                     f'{self._stderr()}')
            assert time.monotonic() < deadline, 'no ready report'
            time.sleep(0.05)
        self.ready = json.loads(text.split('\n', 1)[0])
        self.qmp = QMP(self.qmp_path, timeout)

    def _stderr(self):
        with open(self.err_path, encoding='utf-8') as f:
            return f.read()

    def finish(self, timeout=120):
        """Quit, reap, check; the 'done' report."""
        qmp, self.qmp = self.qmp, None
        qmp.quit()
        self.proc.wait(timeout=timeout)
        err = self._stderr()
        assert self.proc.returncode == 0, (
            f'child exited with {self.proc.returncode}:\n{err}')
        assert not any(r in err for r in SANITIZER_REPORTS), (
            f'a sanitizer reported an error:\n{err}')
        with open(self.out_path, encoding='utf-8') as f:
            return json.loads(f.read().splitlines()[-1])

    def kill(self):
        """Cleanup: close QMP and kill the child if it still runs."""
        if self.qmp is not None:
            self.qmp.sock.close()
            self.qmp = None
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()


def migrate(tmp, decprot):
    """A source with DECPROT0 = decprot migrated to a file and into a
    fresh destination: (source ready, destination ready, destination
    done, the stream)."""
    stream = os.path.join(tmp, f'{decprot}.mig')
    children = []
    try:
        src = MigChild('source', tmp, decprot)
        children.append(src)
        src.qmp.cmd('migrate', uri=f'file:{stream}')
        info = src.qmp.wait_migration()
        assert info['status'] == 'completed', info
        src.finish()
        dst = MigChild('dest', tmp)
        children.append(dst)
        dst.qmp.cmd('migrate-incoming', uri=f'file:{stream}',
                    **{'exit-on-error': False})
        info = dst.qmp.wait_migration()
        assert info['status'] == 'completed', info
        done = dst.finish()
    finally:
        for c in children:
            c.kill()
    with open(stream, 'rb') as f:
        data = f.read()
    # D90: the TrustZone-aware GPIO's SECCFGR, written by the source,
    # reset in the destination, loaded from the "seccfgr" subsection
    assert [src.ready['gz'], dst.ready['gz'], done['gz']] == \
        [0x5A, 0xFF, 0x5A], (src.ready, dst.ready, done)
    assert b'stm32l4x5-gpio/seccfgr' in data
    return src.ready['state'], dst.ready['state'], done['state'], data


def test_gate_migration():
    """U376: the deny levels migrate; a stream without the per-direction
    subsection clears the destination's per-direction levels."""
    ok, err = 'ok', 'err'
    sub = b'pyqemu-attrs-gate/direction'
    # the destination after its reset: both peripherals secure, the
    # ETZPC drove the non-secure lines of both gates high
    reset = [[ok, err, err], [ok, err, err], 0, [ok, err, err]]
    with tempfile.TemporaryDirectory(prefix='pyqemu-u376-') as tmp:
        _check_migration(tmp, ok, err, sub, reset)


def _check_migration(tmp, ok, err, sub, reset):
    # both non-secure: every level low, no subsection (the stream of a
    # gate with only world-only levels is the first version's); the
    # load must clear the destination's per-direction levels
    v = (3 << 10) | (3 << 12) | (3 << 14)
    src, dst, done, data = migrate(tmp, hex(v))
    assert src == [[ok, ok, ok], [ok, ok, ok], v, [ok, ok, ok]], src
    assert dst == reset, dst
    assert sub not in data, data.count(sub)
    # the port's levels are always sent (U395)
    assert data.count(b'pyqemu-attrs-iommu') >= 1
    assert done == [[ok, ok, ok], [ok, ok, ok], v, [ok, ok, ok]], done
    # I2C4 read non-secure/write secure (0b01), the other one MCU
    # isolated (0b10): the subsection is sent and loaded, the world-only
    # levels of the strict gate too
    # and the port non-secure read only (0b01)
    v = (1 << 10) | (2 << 12) | (1 << 14)
    src, dst, done, data = migrate(tmp, hex(v))
    assert src == [[ok, ok, err], [err, err, err], v, [ok, ok, err]], src
    assert dst == reset, dst
    assert data.count(sub) >= 1, data.count(sub)
    assert done == [[ok, ok, err], [err, err, err], v, [ok, ok, err]], done


test_gate_migration.machine = True


def main():
    global PKGDIR, MODULE  # pylint: disable=global-statement
    parser = argparse.ArgumentParser()
    parser.add_argument('--pkgdir', default=PKGDIR)
    parser.add_argument('--module', default=MODULE)
    args = parser.parse_args()
    PKGDIR, MODULE = args.pkgdir, args.module
    reason = _skip_reason()
    failed = ran = 0
    for name, fn in sorted(globals().items()):
        if not name.startswith('test_') or not callable(fn):
            continue
        if getattr(fn, 'machine', False) and reason:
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
