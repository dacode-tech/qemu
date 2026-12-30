#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# Guest-initiated machine reset from a Python peripheral (qemu:U472,
# D88 2A): the pure-Python PeripheralHandle request
# (request_system_reset, system_reset_pending) and, with a build tree,
# its commit in a local machine whose guest writes a reset register:
#
# - a generic peripheral requests the reset from its write() callback;
#   the extension commits qemu_system_reset_request(guest reset) after
#   the callback, the main loop resets the machine (the peripheral's
#   reset() runs, the CPU restarts at its reset vector) and the guest,
#   seeing its RAM marker, reads the peripheral's reset count;
# - the STM32MP1 RCC (`Rcc` over a synthetic SVD block with the
#   RCC_MP_GRSTCSETR/RCC_MP_RSTSSETR registers): a guest write of
#   MPSYSRST resets the machine, after which RCC_MP_RSTSSETR reads
#   MPSYSRSTF and the other RCC registers their reset values.
#
# Every machine runs in a fresh child process.
#
# Run (on an ASan/UBSan build, preload the runtime as
# tests/pyqemu/meson.build does):
#   <build>/pyvenv/bin/python3 tests/pyqemu/test_peripheral_reset.py \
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


# --- pure Python ------------------------------------------------------------

def test_handle_reset_api():
    """The handle's reset request list, as the extension shares it."""
    h = pp.PeripheralHandle('r', 0, ())
    req = h._reset_req                 # pylint: disable=protected-access
    assert req == [False] and h.system_reset_pending is False
    h.request_system_reset()
    assert req == [True] and h.system_reset_pending is True
    h.request_system_reset()           # two before a commit are one
    assert req == [True]
    req[0] = False                     # the extension committed it
    assert h.system_reset_pending is False


# --- a local machine --------------------------------------------------------

CHILD = r'''
import json, os, signal, sys, threading, time
from pyqemu.board import *
from pyqemu.machines.stm32mp1 import Rcc, rcc_init
import test_stm32mp157c_dk2 as dk2t

target, mode = sys.argv[1], sys.argv[2]
CPU_TYPE = 'cortex-a15-arm-cpu'
MARK = 0x8000
out = {}


def movw(rd, imm):
    return 0xe3000000 | (imm >> 12) << 16 | rd << 12 | imm & 0xfff


def movt(rd, imm):
    return 0xe3400000 | (imm >> 12) << 16 | rd << 12 | imm & 0xfff


def program(reg, status):
    """Write 1 to reg once (RAM marker at MARK), spin; after the reset
    read reg - reg_off + status into MARK + 4, set MARK + 8, idle."""
    words = (
        movw(0, reg & 0xffff), movt(0, reg >> 16),       # r0 = reg
        movw(3, MARK),                                   # r3 = MARK
        0xe3a01001,                                      # mov r1, #1
        0xe5932000,                                      # ldr r2, [r3]
        0xe3520000,                                      # cmp r2, #0
        0x1a000002,                                      # bne after
        0xe5831000,                                      # str r1, [r3]
        0xe5801000,                                      # str r1, [r0]
        0xeafffffe,                                      # b .
        0xe5904000 | status,                             # ldr r4, [r0, #s]
        0xe5834004,                                      # str r4, [r3, #4]
        0xe3a05001,                                      # mov r5, #1
        0xe5835008,                                      # str r5, [r3, #8]
        0xe320f003,                                      # wfi
        0xeafffffd,                                      # b .-4
    )
    return b''.join(w.to_bytes(4, 'little') for w in words)


done = threading.Event()


class Resetter(Peripheral):
    """Requests a machine reset on a write of 1 at 0; reads 0x1C as
    the number of its resets."""

    REGIONS = (MMIORegion('regs', 0x100, valid=AccessSize(4, 4),
                          impl=AccessSize(4, 4)),)

    def __init__(self):
        self.resets = []
        self.writes = []

    def reset(self, kind):
        self.resets.append(str(kind))

    def read(self, region, offset, size, attrs):
        if offset == 0x1C:
            done.set()
            return len(self.resets)
        return 0

    def write(self, region, offset, value, size, attrs):
        self.writes.append([offset, value])
        if offset == 0 and value == 1:
            self.handle.request_system_reset()
            # recorded only: the commit follows the callback
            out['pending_in_callback'] = self.handle.system_reset_pending


class RecordingRcc(Rcc):
    """The STM32MP1 RCC, counting its resets and noting the status
    read of the guest."""

    def __init__(self, **init):
        super().__init__(**init)
        self.resets = 0

    def reset(self, kind):
        self.resets += 1
        super().reset(kind)

    def read(self, region, offset, size, attrs):
        if offset == 0x420:
            done.set()
        return super().read(region, offset, size, attrs)


class Refused(Peripheral):
    """Requests a reset where the commit must drop it: in reset() (a
    loop otherwise) and in a write() that raises."""

    REGIONS = (MMIORegion('regs', 0x100, valid=AccessSize(4, 4),
                          impl=AccessSize(4, 4)),)

    def __init__(self):
        self.resets = 0

    def reset(self, kind):
        self.resets += 1
        self.handle.request_system_reset()

    def read(self, region, offset, size, attrs):
        return 0

    def write(self, region, offset, value, size, attrs):
        self.handle.request_system_reset()
        raise RuntimeError('refused on purpose')


if mode == 'generic':
    periph, base, reg, status = Resetter(), 0x4000_0000, 0x4000_0000, 0x1C
elif mode == 'refused':
    periph, base, reg, status = Refused(), 0x4000_0000, None, None
else:
    periph = RecordingRcc(**rcc_init(dk2t.tree_block()))
    base, reg, status = 0x5000_0000, 0x5000_0404, 0x420 - 0x404


devs = {}


def build(m):
    m.add_cpu(CPU_TYPE)
    m.add_ram('sram', 0, 0x1_0000)
    # wfi; b .-4 for the refused mode: the guest never accesses
    m.memory.write(0, bytes.fromhex('03f020e3fdffffea') if reg is None
                   else program(reg, status))
    devs['p'] = m.add_peripheral(periph, base=base)


m = Machine.local(target, build)
if mode == 'refused':
    binding = devs['p']._binding
    out['ready_resets'] = periph.resets
    out['errors_ready'] = [binding.errors, binding.last_error]
    try:
        m.memory.write(0x4000_0000, (1).to_bytes(4, 'little'))
        out['write'] = 'ok'
    except Exception as e:  # pylint: disable=broad-except
        out['write'] = type(e).__name__
    out['pending_after_write'] = periph.handle.system_reset_pending
    out['errors_write'] = binding.errors
    # run a while: no reset may come (nothing was handed to QEMU)
    threading.Thread(target=lambda: (time.sleep(1.0), os.kill(
        os.getpid(), signal.SIGTERM)), daemon=True).start()
    out['status'] = m.run()
    out['resets'] = periph.resets
    out['errors'] = [binding.errors, binding.last_error]
    m.close()
    print(json.dumps(out))
    sys.exit(0)
if mode == 'generic':
    out['ready_resets'] = len(periph.resets)
else:
    out['ready_resets'] = periph.resets
    # firmware state the reset must clear: HSEON, a flag
    m.memory.write(0x5000_000C, (1 << 8).to_bytes(4, 'little'))
    m.memory.write(0x5000_0420, (1).to_bytes(4, 'little'))


def stop():
    done.wait(60)
    time.sleep(0.05)
    os.kill(os.getpid(), signal.SIGTERM)


threading.Thread(target=stop, daemon=True).start()
out['status'] = m.run()
out['done'] = done.is_set()
mem = m.memory.read(MARK, 12)
out['ram'] = [int.from_bytes(mem[i:i + 4], 'little') for i in (0, 4, 8)]
out['pending_after'] = periph.handle.system_reset_pending
if mode == 'generic':
    out['resets'] = periph.resets
    out['writes'] = periph.writes
else:
    out['resets'] = periph.resets
    out['rcc'] = [periph.peek(o) for o in (0x0C, 0x404, 0x420)]
m.close()
print(json.dumps(out))
'''


def run_child(mode, timeout=240):
    env = dict(os.environ)
    env['PYTHONPATH'] = os.pathsep.join([PKGDIR, SRCROOT, TESTS])
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    proc = subprocess.run([sys.executable, '-c', CHILD, _target(), mode],
                          env=env, cwd=PKGDIR, check=False, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=timeout)
    assert proc.returncode == 0, (
        f'child exited with {proc.returncode}:\n{proc.stderr}')
    assert not any(r in proc.stderr for r in SANITIZER_REPORTS), proc.stderr
    return json.loads(proc.stdout.splitlines()[-1])


def test_reset_generic():
    """A peripheral's guest-triggered reset request resets the machine
    once: reset() ran, the CPU restarted and saw it."""
    out = run_child('generic')
    assert out['done'] and out['status'] == 0, out
    assert out['pending_in_callback'] is True, out
    assert out['pending_after'] is False, out
    # one reset after the machine-ready one(s), a cold reset
    ready = out['ready_resets']
    assert ready >= 1 and len(out['resets']) == ready + 1, out
    assert out['resets'][-1] == str(pp.ResetType.COLD), out
    # the request write, then (after the reset) the status read
    assert out['writes'] == [[0, 1]], out
    # marker, the reset count the restarted guest read, done
    assert out['ram'] == [1, ready + 1, 1], out


test_reset_generic.machine = True


def test_reset_refused():
    """
    U472 review: a reset requested in reset() is dropped (no reset
    loop), and one requested by a write() that raised is dropped too;
    each is a recorded callback error, the machine runs on unreset.
    """
    out = run_child('refused')
    ready = out['ready_resets']
    # the machine-ready reset's request was dropped and recorded
    assert ready >= 1, out
    assert out['errors_ready'][0] == ready, out
    assert 'read or write callback' in out['errors_ready'][1], out
    # the raising write: MEMTX_ERROR, request dropped, two errors more
    # (the write's own and the dropped request)
    assert out['write'] == 'MemoryAccessError', out
    assert out['pending_after_write'] is False, out
    assert out['errors_write'] == ready + 2, out
    # one second of run: no reset (so no loop)
    assert out['status'] == 0 and out['resets'] == ready, out
    assert out['errors'][0] == ready + 2, out


test_reset_refused.machine = True


def test_reset_rcc():
    """U472: a guest RCC_MP_GRSTCSETR.MPSYSRST write resets the
    machine; RCC_MP_RSTSSETR then reads MPSYSRSTF (and the kept flag),
    the other RCC registers their reset values."""
    out = run_child('rcc')
    assert out['done'] and out['status'] == 0, out
    assert out['pending_after'] is False, out
    assert out['resets'] == out['ready_resets'] + 1, out
    # the guest read RSTSSETR after the reset: PORRSTF kept, MPSYSRSTF
    assert out['ram'] == [1, 1 | 1 << 6, 1], out
    # OCENSETR back to HSION only; GRSTCSETR reads 0
    assert out['rcc'] == [0x1, 0, 1 | 1 << 6], out


test_reset_rcc.machine = True


def main():
    global PKGDIR, MODULE  # pylint: disable=global-statement
    parser = argparse.ArgumentParser()
    parser.add_argument('--pkgdir', default=PKGDIR)
    parser.add_argument('--module', default=MODULE)
    parser.add_argument('-k', dest='only', default=None)
    args = parser.parse_args()
    PKGDIR, MODULE = args.pkgdir, args.module
    failed = ran = skipped = 0
    for name, fn in sorted(globals().items()):
        if not name.startswith('test_') or not callable(fn):
            continue
        if args.only is not None and args.only not in name:
            continue
        reason = _skip_reason() if getattr(fn, 'machine', False) else None
        if reason:
            skipped += 1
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
