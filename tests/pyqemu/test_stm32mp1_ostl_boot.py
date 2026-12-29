#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# The STM32MP157C-DK2 full boot of the pinned OpenSTLinux SD chain, stage
# S1 (U375/U460; D87): a spawned DK2 (`stm32mp157c_dk2:build`, two CPUs)
# with the console UART4 to a file, the generated OP-TEE SD card as a
# fresh-run snapshot, and the pinned TF-A BL2 FSBL handed over through
# the board's mask-ROM target ('rom', format 'stm32-v1', the DK2 SD
# BOOT_CONTEXT).  The test waits for BL2's board banner ("Model:
# STMicroelectronics STM32MP157C-DK2 ...") and its "Bootrom
# authentication succeeded" line on the console (S1), then (S3,
# qemu:U469) for the STPMIC1 version, the SDMMC1 boot device, the
# DDR size BL2 logs once stm32mp1_ddr_init has passed (the DDR PHY
# ZQ0SR0.ZDONE ready value), BL2's "Booting BL32" handoff and OP-TEE's
# early console line.  Later stages extend the expected lines.
#
# Timebase (U469, user choice, test-only): the machine runs under
# `ICOUNT` (``-icount shift=0,sleep=off``, so round-robin single-thread
# TCG): the guest clock counts instructions, not host time.  BL2's
# SDMMC FIFO read loop has a 2 s timeout, and on an ASan/UBSan debug
# build each MMIO access costs tens of microseconds of host time (an
# I/O recompile and longjmp per access), so under the host clock the
# FIP read timed out.  The default product timebase is unchanged.
#
# Opt-in: it runs only with PYQEMU_OSTL_TEST=1, the pinned STM32MP157
# SVD and the pinned OpenSTLinux members in the user input cache (no
# fetch), and the built ROM stub (<build>/pyqemu/machines/
# stm32mp1_rom_stub.bin, built by default when llvm-mc/llvm-objcopy are
# found).  The first run generates the SD card image (about 549 MiB of
# qcow2) in the user state's media/ directory; later runs reuse it.
#
# Also a script, for a manual boot with a longer wait or another line:
#
#   PYQEMU_OSTL_TEST=1 <build>/pyvenv/bin/python3 \
#       tests/pyqemu/test_stm32mp1_ostl_boot.py --pkgdir <build>/pyqemu \
#       [--log console.log] [--wait 120] [--until 'BL2: Booting BL32']
#
# (on an ASan/UBSan build, with the environment of
# tests/pyqemu/meson.build).

import argparse
import os
import re
import sys
import tempfile
import time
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
import test_media as tm  # noqa: E402
from pyqemu import catalogue as cat  # noqa: E402
from pyqemu.ir import ProvenanceError  # noqa: E402
from pyqemu.machines import stm32mp1_media as stm  # noqa: E402

SANITIZER_REPORTS = tm.SANITIZER_REPORTS
#: the catalogue role of the pinned TF-A BL2 STM32 image
FSBL_ROLE = 'fsbl'
#: BL2's board banner (S1): the pinned DK2 BL2 DTB's model
MODEL_LINE = 'Model: STMicroelectronics STM32MP157C-DK2 Discovery Board'
#: BL2 logs "succeeded" for any auth_status but 0 or 1, so this line
#: shows the board's BOOT_CONTEXT (D74/G2 0x7CFDD351, D87 D3) reached it
AUTH_LINE = 'Bootrom authentication succeeded'
#: S3 (qemu:U469): BL2 read the STPMIC1 over I2C4, booted from SDMMC1
#: and initialised the DDR (the board's 512 MiB)
PMIC_LINE = 'INFO:    PMIC version = 0x21'
SDMMC_LINES = ('INFO:    Using SDMMC', 'INFO:      Instance 1')
DDR_LINE = 'INFO:    Memory size = 0x20000000 (512 MB)'
#: S3: BL2 loaded the FIP images and hands over to OP-TEE (BL32)
BL32_LINE = 'NOTICE:  BL2: Booting BL32'
#: OP-TEE's early console on the DK2's UART4, its first line
OPTEE_LINE = 'I/TC: Early console on UART#4'
#: the spawned machine's -icount (test-only timebase, module comment);
#: icount requires single-thread TCG
ICOUNT = 'shift=0,sleep=off'
TCG_THREAD = 'single'
#: seconds a spawned build may take (the first one generates the card)
LAUNCH_TIMEOUT = 900
#: seconds to wait for the console line (an ASan/UBSan build is slow)
WAIT = 180


def fsbl_path():
    """The pinned FSBL from the user cache (installed from a local
    archive if its slot is empty; no fetch).  ProvenanceError when it
    is not available."""
    cache = cat.InputCache.user(allow_fetch=False)
    return str(cache.member(stm.CATALOGUE_ID, FSBL_ROLE).path)


def stub_path(pkgdir):
    """The built ROM stub next to the extension's package directory."""
    return os.path.join(pkgdir, 'machines', 'stm32mp1_rom_stub.bin')


def build_args(log, fsbl):
    """The `stm32mp157c_dk2.build` arguments of the S1 boot."""
    return {'console': {'kind': 'file', 'path': os.path.abspath(log)},
            'sdcard': {'generate': {}, 'snapshot': True},
            'firmware': [{'target': 'rom', 'path': fsbl,
                          'format': 'stm32-v1'}]}


def boot(pkgdir, log, *, until=MODEL_LINE, wait=WAIT, fsbl=None,
         target='arm'):
    """
    Spawn the DK2 with the S1 boot (`build_args`), wait up to ``wait``
    seconds for ``until`` (a regular expression) on the console log
    ``log``, and close the machine.  Returns (found, console text,
    ``info registers`` when not found, the child's output).
    """
    # pylint: disable=import-outside-toplevel
    from pyqemu.board import Machine
    if fsbl is None:
        fsbl = fsbl_path()
    pat = re.compile(until)
    found = False
    regs = ''
    with Machine.spawn(target, 'pyqemu.machines.stm32mp157c_dk2:build',
                       cpus=2, icount=ICOUNT, tcg_thread=TCG_THREAD,
                       pythonpath=[pkgdir, SRCROOT, TESTS],
                       build_args=build_args(log, fsbl),
                       launch_timeout=LAUNCH_TIMEOUT) as p:
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            if os.path.isfile(log):
                with open(log, 'r', errors='replace') as fh:
                    if pat.search(fh.read()):
                        found = True
                        break
            time.sleep(0.5)
        if not found:
            regs = p.qmp('human-monitor-command',
                         **{'command-line': 'info registers'})
    text = ''
    if os.path.isfile(log):
        with open(log, 'r', errors='replace') as fh:
            text = fh.read()
    return found, text, regs, p.output or ''


def _skip():
    if os.environ.get('PYQEMU_OSTL_TEST') != '1':
        return 'PYQEMU_OSTL_TEST=1 is not set'
    if not PKGDIR:
        return 'PYQEMU_PKGDIR (the <build>/pyqemu directory) is not set'
    if MODULE.split('_qemu_', 1)[-1] != 'arm':
        return 'the boot uses the arm target'
    if not os.path.isfile(stub_path(PKGDIR)) and \
            not os.environ.get('PYQEMU_STM32MP1_ROM_STUB'):
        return f'the ROM stub {stub_path(PKGDIR)} is not built'
    reason = tm._skip_svd() or tm._skip_ostl()  # noqa  pylint: disable=W0212
    if reason:
        return reason
    try:
        fsbl_path()
    except ProvenanceError as e:
        return f'the pinned FSBL is not available ({e})'
    return None


def test_bl2_model_line():
    """
    S1: the pinned BL2 starts, prints the DK2 Model line and logs the
    board's BootAPIContext auth_status.
    """
    with tempfile.TemporaryDirectory(prefix='u460-') as tmp:
        log = os.path.join(tmp, 'console.log')
        # wait for the later of the two lines; BL2 prints it after Model
        found, text, regs, output = boot(PKGDIR, log, until=AUTH_LINE)
    print(text)
    assert not any(r in output for r in SANITIZER_REPORTS), output
    assert found, f'no {AUTH_LINE!r} on the console:\n{text}\n{regs}'
    assert 'NOTICE:  CPU: STM32MP157C' in text, text
    assert MODEL_LINE in text, text


def test_bl2_boots_bl32():
    """
    S3: BL2 reads the PMIC version, boots from SDMMC1 instance 1,
    passes stm32mp1_ddr_init (it logs the DDR size), loads the FIP and
    boots BL32, and OP-TEE prints its early console line.
    """
    with tempfile.TemporaryDirectory(prefix='u469-') as tmp:
        log = os.path.join(tmp, 'console.log')
        found, text, regs, output = boot(PKGDIR, log,
                                         until=re.escape(OPTEE_LINE))
    print(text)
    assert not any(r in output for r in SANITIZER_REPORTS), output
    assert found, f'no {OPTEE_LINE!r} on the console:\n{text}\n{regs}'
    for line in (MODEL_LINE, AUTH_LINE, PMIC_LINE, *SDMMC_LINES,
                 DDR_LINE, BL32_LINE):
        assert line in text, (line, text)
    assert text.index(DDR_LINE) < text.index(BL32_LINE) < \
        text.index(OPTEE_LINE), text
    # BL2 only: OP-TEE's own output after the handoff is a later stage
    bl2 = text[:text.index(OPTEE_LINE)]
    assert 'PANIC' not in bl2 and 'ERROR:' not in bl2, bl2


def main():
    global PKGDIR, MODULE  # pylint: disable=global-statement
    parser = argparse.ArgumentParser()
    parser.add_argument('--pkgdir', default=PKGDIR)
    parser.add_argument('--module', default=MODULE)
    parser.add_argument('--log', default=None,
                        help='boot once, keeping this console log')
    parser.add_argument('--until', default=MODEL_LINE)
    parser.add_argument('--wait', type=float, default=WAIT)
    args = parser.parse_args()
    PKGDIR, MODULE = args.pkgdir, args.module
    reason = _skip()
    if reason:
        print(f'SKIP test_bl2_model_line, test_bl2_boots_bl32: {reason}')
        return 77
    if args.log:
        found, text, regs, output = boot(PKGDIR, args.log,
                                         until=args.until, wait=args.wait)
        print(text)
        if not found:
            print(regs)
            print(output, file=sys.stderr)
        return 0 if found else 1
    failed = 0
    for test in (test_bl2_model_line, test_bl2_boots_bl32):
        try:
            test()
            print(f'PASS {test.__name__}')
        except Exception:  # pylint: disable=broad-except
            print(f'FAIL {test.__name__}')
            traceback.print_exc()
            failed += 1
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
