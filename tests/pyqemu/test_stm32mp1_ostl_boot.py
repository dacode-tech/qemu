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
# early console line, then (S4, qemu:U472) OP-TEE's primary CPU init
# past the TZC-400 probe (byte reads of its component ID) and the
# HSI/CSI calibration on TIM15 (the RCC's tim15_k/hsi_ck/csi_ck clocks,
# D88) to its normal-world handoff, and U-Boot's banner and DRAM line.
# Since D89 (U472) the USER button reads released, so U-Boot does not
# enter STM32CubeProgrammer download mode, and a guest reset reloads
# the mask-ROM handoff.  Manual runs (U472) with this timebase reach
# U-Boot's autoboot, the kernel ("Starting kernel ...", "Booting Linux
# on physical CPU 0x0"); since D90 removed the false ETZPC DECPROT 6
# GPIOZ gate (GPIOZ is secured by its own SECCFGR) Linux registers the
# GPIOZ bank and runs /init; since U481 modelled LPTIM4 (the tick
# broadcast clockevent of the CPU idle state, whose SVD stub never
# raised its interrupt: CPU1 then waited for a broadcast tick forever,
# an rcu_preempt stall from ~161 s guest time) it reaches the serial
# login prompt at ~320 s guest time (about 25 minutes of host time on a
# non-sanitizer build, --until 'login:').  On this ASan/UBSan build
# Linux takes far longer, so the test
# asserts up to U-Boot's DRAM line and that U-Boot does not see the
# USER button pressed.  Later stages extend the expected lines.
#
# Timebase (U469, U472, user choices, test-only): the machine runs
# under `ICOUNT` (``-icount shift=4,sleep=off``, so round-robin
# single-thread TCG): the guest clock counts 16 ns per instruction, not
# host time.  BL2's SDMMC FIFO read loop has a 2 s timeout, and on an
# ASan/UBSan debug build each MMIO access costs tens of microseconds
# of host time (an I/O recompile and longjmp per access), so under the
# host clock the FIP read timed out.  With shift=0 U-Boot's 1 s
# autoboot countdown (udelay polling CNTPCT) advanced the guest clock
# by about 0.6 ms per host second, so it never finished in a test's
# time; shift=4 (U472, option A) gets through it (shift=3 too, more
# slowly).  The default product timebase is unchanged.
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
#: BL2's CPU banner (TF-A's NOTICE; U-Boot prints its own "CPU:" line
#: without the prefix): once per run of BL2
BL2_CPU_LINE = 'NOTICE:  CPU: STM32MP157C'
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
#: S4 (qemu:U472): OP-TEE's primary CPU init got past the TZC-400 probe
#: (stm32mp1_tzc_probe reads the component ID by bytes) and logs its
#: platform DT and ST profile
OPTEE_INIT_LINE = 'I/TC: Primary CPU initializing'
OPTEE_DT_LINE = 'I/TC: Platform stm32mp1: DT stm32mp157c-dk2.dts'
OPTEE_PROFILE_LINE = \
    'I/TC: OP-TEE ST profile: secure_and_system_services'
#: S4 (U472, D88): past the TIM15 HSI/CSI calibration, OP-TEE hands over
#: to the normal world, and U-Boot (BL33) prints its banner and the DDR
OPTEE_NW_LINE = 'I/TC: Primary CPU switching to normal world boot'
UBOOT_LINE = 'U-Boot 2026.04-stm32mp-r1'
UBOOT_DRAM_LINE = 'DRAM:  512 MiB'
#: U472 (D89): U-Boot's download-mode line, absent with the USER button
#: released
UBOOT_DOWNLOAD_LINE = 'STM32Programmer key pressed'
#: the spawned machine's -icount (test-only timebase, module comment);
#: icount requires single-thread TCG
ICOUNT = 'shift=4,sleep=off'
TCG_THREAD = 'single'
#: seconds a spawned build may take (the first one generates the card)
LAUNCH_TIMEOUT = 900
#: seconds to wait for the console line (an ASan/UBSan build is slow)
WAIT = 180
#: seconds to wait for U-Boot's DRAM line (S4: OP-TEE's init and
#: U-Boot's start take minutes more on an ASan/UBSan build)
S4_WAIT = 600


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
         target='arm', icount=None):
    """
    Spawn the DK2 with the S1 boot (`build_args`), wait up to ``wait``
    seconds for ``until`` (a regular expression) on the console log
    ``log``, and close the machine.  Returns (found, console text,
    ``info registers`` when not found, the child's output, the ``data``
    of every QMP ``RESET`` event: the machine-ready reset sends none, a
    guest reset such as the RCC's ``MPSYSRST`` one with reason
    ``guest-reset``).
    """
    # pylint: disable=import-outside-toplevel
    from pyqemu.board import Machine
    if fsbl is None:
        fsbl = fsbl_path()
    pat = re.compile(until)
    found = False
    regs = ''
    with Machine.spawn(target, 'pyqemu.machines.stm32mp157c_dk2:build',
                       cpus=2, icount=icount or ICOUNT,
                       tcg_thread=TCG_THREAD,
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
        resets = [e.get('data', {}) for e in p.events.drain()
                  if e.get('event') == 'RESET']
    text = ''
    if os.path.isfile(log):
        with open(log, 'r', errors='replace') as fh:
            text = fh.read()
    return found, text, regs, p.output or '', resets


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
        found, text, regs, output, _resets = boot(PKGDIR, log,
                                                  until=AUTH_LINE)
    print(text)
    assert not any(r in output for r in SANITIZER_REPORTS), output
    assert found, f'no {AUTH_LINE!r} on the console:\n{text}\n{regs}'
    assert 'NOTICE:  CPU: STM32MP157C' in text, text
    assert MODEL_LINE in text, text


def test_bl2_boots_bl32():
    """
    S3: BL2 reads the PMIC version, boots from SDMMC1 instance 1,
    passes stm32mp1_ddr_init (it logs the DDR size), loads the FIP and
    boots BL32, and OP-TEE prints its early console line.  S4: OP-TEE's
    primary CPU init gets past the TZC-400 probe and the TIM15
    calibration without an abort or panic, hands over to the normal
    world, and U-Boot prints its banner and DRAM size.
    """
    with tempfile.TemporaryDirectory(prefix='u469-') as tmp:
        log = os.path.join(tmp, 'console.log')
        found, text, regs, output, resets = boot(
            PKGDIR, log, until=re.escape(UBOOT_DRAM_LINE), wait=S4_WAIT)
    print(text)
    assert not any(r in output for r in SANITIZER_REPORTS), output
    assert found, \
        f'no {UBOOT_DRAM_LINE!r} on the console:\n{text}\n{regs}'
    order = (MODEL_LINE, AUTH_LINE, PMIC_LINE, *SDMMC_LINES, DDR_LINE,
             BL32_LINE, OPTEE_LINE, OPTEE_INIT_LINE, OPTEE_DT_LINE,
             OPTEE_PROFILE_LINE, OPTEE_NW_LINE, UBOOT_LINE,
             UBOOT_DRAM_LINE)
    for line in order:
        assert line in text, (line, text)
    assert [text.index(x) for x in order] == \
        sorted(text.index(x) for x in order), text
    # BL2 only: OP-TEE's own output after the handoff is a later stage
    bl2 = text[:text.index(OPTEE_LINE)]
    assert 'PANIC' not in bl2 and 'ERROR:' not in bl2, bl2
    # S4: no OP-TEE abort or panic from its start to the U-Boot banner
    # (U472: the TZC-400 byte reads, the TIM15 calibration)
    tee = text[text.index(OPTEE_LINE):text.index(UBOOT_LINE)]
    assert 'E/TC:' not in tee and 'Panic' not in tee, tee
    # and no reset restarted the chain: no QMP RESET event (a guest
    # reset, e.g. OP-TEE's panic through RCC MPSYSRST, sends one), and,
    # as the reset reloads the mask-ROM handoff (D89 2A), BL2 ran once
    assert resets == [], resets
    assert text.count(BL2_CPU_LINE) == 1, text
    assert text.count(BL32_LINE) == 1, text
    # D89: the USER button reads released: no download mode (U-Boot
    # prints the line after DRAM, so this holds up to where we stop)
    assert UBOOT_DOWNLOAD_LINE not in text, text


def main():
    global PKGDIR, MODULE  # pylint: disable=global-statement
    parser = argparse.ArgumentParser()
    parser.add_argument('--pkgdir', default=PKGDIR)
    parser.add_argument('--module', default=MODULE)
    parser.add_argument('--log', default=None,
                        help='boot once, keeping this console log')
    parser.add_argument('--until', default=MODEL_LINE)
    parser.add_argument('--wait', type=float, default=WAIT)
    parser.add_argument('--icount', default=None,
                        help=f'the -icount of a --log boot (default '
                             f'{ICOUNT})')
    args = parser.parse_args()
    PKGDIR, MODULE = args.pkgdir, args.module
    reason = _skip()
    if reason:
        print(f'SKIP test_bl2_model_line, test_bl2_boots_bl32: {reason}')
        return 77
    if args.log:
        found, text, regs, output, _resets = boot(
            PKGDIR, args.log, until=args.until, wait=args.wait,
            icount=args.icount)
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
