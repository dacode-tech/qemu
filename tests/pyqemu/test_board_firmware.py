#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# The D79 SoC/board/script layering and the unified firmware-loading API
# (U446; D68, D69, D79, D81, D84, D86): pyqemu.machines.stm32mp157 (the
# SoC constructor soc_ir), pyqemu.machines.stm32mp157c_dk2 (the board:
# machine_ir over the SoC, construct/build, Dk2Board) and
# pyqemu.firmware (FirmwareTarget, MemoryTarget, MediaTarget, Board,
# FirmwareLoad).
#
# - pure Python: the board IR is the SoC IR with the DK2's choices, the
#   SoC's board parameters (UARTs, SD slots, oscillators, DDR) and their
#   errors, the board module's re-exports, FirmwareLoad, the board
#   argument checks made before the machine is touched, and the media
#   target over an in-memory drive (GPT read back, raw loads at an
#   offset and into a partition, every refusal);
# - in a fresh child per scenario, the DK2 over the pinned ST SVD
#   (skipped without it): the full boot, a raw blob and an ELF loaded
#   into the secure view's boot ROM through the board (invisible in the
#   system memory, reloaded by a reset), a raw image written into a GPT
#   partition of the SD card served on SDMMC1 and read back through the
#   SDMMC1 host, the board's console chardev and devices, a
#   FirmwareLoad list, the load errors in the hook and after it; the
#   direct boot through the board API (D69 plan, images in DDR) with a
#   full-mode load beside it; and build(firmware=..., sdcard=...) of a
#   spawned child.
#
# Run, with the build tree's pyvenv (on an ASan/UBSan build, with the
# environment of tests/pyqemu/meson.build):
#
#   <build>/pyvenv/bin/python3 tests/pyqemu/test_board_firmware.py \
#       --pkgdir <build>/pyqemu

import argparse
import dataclasses
import enum
import hashlib
import json
import os
import re
import struct
import subprocess
import sys
import tempfile
import traceback
import zlib
from pathlib import Path

PKGDIR = os.environ.get('PYQEMU_PKGDIR')
MODULE = os.environ.get('PYQEMU_MODULE', 'qemu._qemu_arm')
TESTS = os.path.dirname(os.path.abspath(__file__))
SRCROOT = os.path.dirname(os.path.dirname(TESTS))
for p in (os.path.join(SRCROOT, 'python'), SRCROOT, TESTS):
    if p not in sys.path:
        sys.path.insert(0, p)
sys.dont_write_bytecode = True

# pylint: disable=wrong-import-position
import stm32mp157_synth as synth  # noqa: E402
import test_media as tm  # noqa: E402
from pyqemu import firmware as fw  # noqa: E402
from pyqemu import media  # noqa: E402
from pyqemu.construct import prepare  # noqa: E402
from pyqemu.ir import DuplicateNameError, IRQRef, SchemaError  # noqa: E402
from pyqemu.machines import stm32mp157 as soc  # noqa: E402
from pyqemu.machines import stm32mp157c_dk2 as dk2  # noqa: E402

SANITIZER_REPORTS = tm.SANITIZER_REPORTS
MIB = 1 << 20
check_raises = tm.check_raises
svd = tm.svd
_skip_svd = tm._skip_svd  # pylint: disable=protected-access

ROM_BLOB = bytes((i * 13 + 5) & 0xff for i in range(0x100))
ROM_BLOB_AT = 0x1000
ELF_SEG = bytes(0xa0 + i for i in range(0x20))
#: the ELF is linked at 0xC0000100 with p_paddr 0x100; loaded at
#: 0x100 + ELF_OFFSET of the secure view (the boot ROM)
ELF_OFFSET = 0x1_0000
RETRAM = 0x3800_0000
RETRAM_BLOB = bytes((i * 7 + 1) & 0xff for i in range(0x80))
CARD_BLOB = bytes((i * 3 + 11) & 0xff | 1 for i in range(3 * 512 + 17))
#: the direct-boot test initrd (test_stm32mp157c_direct.inputs) and the
#: offset in it a full-mode load overlaps
INITRD = b'INITRD' * 1000
OVERLAP_AT = 0x100


def elf32(paddr, data, entry):
    """A one-segment little-endian A32 ELF32 executable (test_firmware_load
    shape) linked at 0xC0000000 + paddr."""
    import test_firmware_load as tfl  # pylint: disable=import-outside-toplevel
    return tfl.elf32([(0xc000_0000 + paddr, paddr, data, len(data),
                       tfl.PF_R | tfl.PF_X)], entry)


def write_inputs(tmp):
    """The firmware files of the scenarios, in ``tmp``."""
    files = {'rom.bin': b'HEAD' + ROM_BLOB + b'TAIL',
             'fw.elf': elf32(0x100, ELF_SEG, 0xc000_0104),
             'retram.bin': RETRAM_BLOB,
             'card.bin': CARD_BLOB,
             'empty.bin': b''}
    for name, data in files.items():
        Path(tmp, name).write_bytes(data)
    return {k: str(Path(tmp, k)) for k in files}


# --- pure Python -----------------------------------------------------------

def _strip(o):
    """``o`` without provenance (the board and the SoC record their own
    file), for comparing IR trees."""
    from pyqemu.ir import Provenance  # pylint: disable=import-outside-toplevel
    if isinstance(o, Provenance):
        return None
    if dataclasses.is_dataclass(o) and not isinstance(o, type):
        return (type(o).__name__,
                tuple((f.name, _strip(getattr(o, f.name)))
                      for f in dataclasses.fields(o)))
    if isinstance(o, (tuple, list)):
        return tuple(_strip(x) for x in o)
    if hasattr(o, 'items'):
        return tuple(sorted((k, _strip(v)) for k, v in o.items()))
    return o


def _canon(o):
    """``o`` as JSON-able data without provenance: dataclasses as
    [type, [field, value]...], mappings and sets sorted, enums by repr,
    bytes as hex."""
    from pyqemu.ir import Provenance  # pylint: disable=import-outside-toplevel
    if isinstance(o, Provenance):
        return None
    if dataclasses.is_dataclass(o) and not isinstance(o, type):
        return [type(o).__name__] + [[f.name, _canon(getattr(o, f.name))]
                                     for f in dataclasses.fields(o)]
    if isinstance(o, (tuple, list)):
        return [_canon(x) for x in o]
    if isinstance(o, (set, frozenset)):
        return sorted(_canon(x) for x in o)
    if hasattr(o, 'items'):
        return [[k, _canon(v)] for k, v in sorted(o.items())]
    if isinstance(o, enum.Enum):
        return repr(o)
    if isinstance(o, bytes):
        return o.hex()
    return o


def ir_digest(machine):
    """The sha256 of a prepared machine IR without provenance and without
    its boot section (which names the test's temporary files)."""
    m = dataclasses.replace(machine, boot=None)
    return hashlib.sha256(json.dumps(_canon(m), sort_keys=True)
                          .encode()).hexdigest()


#: `ir_digest` of the DK2 plans as the pre-U446 single-file module
#: (``git show 41c87afe08:pyqemu/machines/stm32mp157c_dk2.py``) prepared
#: them: the SoC/board split must not change the machine (only
#: provenance moved to the SoC file).  ``synth`` is the synthetic SVD
#: (``strict_gates=False``), ``pinned`` the ST SVD; ``media`` is
#: console='console', sdcard='sdcard'; ``direct`` the direct-boot
#: variant of test_stm32mp157c_direct.direct.  The pinned digests were
#: recomputed after U450 added the DK2 UART props ``usart=False`` (the
#: synthetic SVD has no UART4, so its digests are unchanged), and again
#: after U453 added SDMMC1's ``dma-memory`` link (``LinkRef(view=
#: 'nonsecure')``; the digests with that link removed are the U450 ones),
#: and after U454 added the RCC kernel clock gates (``Rcc`` init ``gates``
#: and ``hsi_hz``, its ``sdmmc1_k``/``sdmmc2_k`` outputs, SDMMC1's
#: ``kclk`` ``clock_in``; the synthetic RCC has no gate register, only
#: the init keys change; without them the digests are the U453 ones),
#: and after U455 added the `IRQLink` ``invert`` field (every link, the
#: synthetic SVD's too) and the DK2 card detect (GPIOB as
#: ``stm32mp1-gpio``, SDMMC1's ``card_inserted`` output, the inverted
#: ``sdmmc1_card_detect`` link; the synthetic SVD has neither SDMMC1
#: nor GPIOB); without both the digests are the U454 ones.  U461 added
#: the DK2's I2C4 (``stm32-i2c-v2`` in place of its SVD stub, its
#: ``i2c4_irq`` link to GIC SPI 95, the ``i2c4-i2c`` bus and the
#: ``i2c4-stpmic1`` device at 0x33; the synthetic SVD has I2C4, so its
#: digests change too): `U461_DIGESTS` are the current DK2 machines,
#: with I2C4 wired, and the same plans with ``i2c={}`` (no I2C wiring)
#: still give the U455 digests (`U455_DIGESTS`, the pre-U446 machines
#: as amended up to U455), so U461 changed nothing else.  Both sets
#: were recomputed after U469 added the DDRPHYC ``ZQ0SR0`` ready value
#: (`ready_overrides`, ZDONE; the synthetic SVD gained the register
#: too); without it the digests are the U461 and U455 ones.  Recomputed
#: again after U472 (D88, D89): the RCC's tree/timers/sysrst/csi_hz
#: init values, its hsi_ck/csi_ck/tim15_k clock outputs and TIM15 as
#: the Python `Tim` clocked by them (pinned SVD only: the synthetic
#: SVD's RCC lacks those registers and yields rtc_ck alone, and it has
#: no TIM15), and the board inputs device driving the USER button
#: (PA14, GPIOA the C GPIO model where the SVD has GPIOA).  Recomputed
#: again after D90 (U472): DECPROT 6 is reserved, so the GPIOZ gate, its
#: view and its three ETZPC links are gone (the synthetic SVD's too, its
#: GPIOZ an ungated stub), GPIOZ is the C GPIO with ``secure-pins`` over
#: the pinned SVD, and the direct variant's DECPROT0 reset is 0x03FFCFFF
#: with GPIOZ's ``seccfgr-reset`` 0.  Recomputed again after U481:
#: over the pinned SVD LPTIM1-LPTIM5 are the Python `Lptim` with their
#: GIC links and ``ker_ck`` from the RCC's new lptim1_k..lptim5_k clock
#: outputs; the RCC init has the ``lptims`` record (empty for the
#: synthetic SVD, which has no LPTIM: that is its only change).
#: Recomputed again after U492 (D92): the three ETH SVD stubs are the
#: one C ``stm32mp1-eth`` node ``eth`` (GIC SPI 61, fixed ``eth_hclk``,
#: the board MAC) behind the unchanged ETH gate and the BSEC ``otp``
#: has the MAC in words 57-58; the synthetic SVD gained the ETH blocks
#: (so its ETH gate too).  Recomputed again after U493 (D92 A3): over
#: the pinned SVD the EXTI stub's ``EXTI_HWCFGR4`` reset is 0x212 (EXTI
#: event 70 direct, `stm32mp157._exti_overrides`); without that
#: override the pinned digests are the U492 ones (checked), and the
#: synthetic SVD has no EXTI, so its digests are unchanged.
#: Recomputed again after U507 (D95 C10 X-a): over the pinned SVD the
#: EXTI stub's ``EXTI_HWCFGR3`` reset is 0x0001FFFE (event 32, UART7,
#: direct); without that override the pinned digests are the U493 ones
#: (checked), and the DK2 ``uarts=`` option, unused here, changes no
#: digest; the synthetic SVD has no EXTI, so its digests are unchanged.
U461_DIGESTS = {
    'synth/default':
        '1d24ebfeb4ce1736006aa072997aac8011110ee2ab828afc7a8c81f99d096bb2',
    'synth/media':
        '1d24ebfeb4ce1736006aa072997aac8011110ee2ab828afc7a8c81f99d096bb2',
    'synth/direct':
        '3cc3ed8f584ae04a57509d222aea36c13fc68769e3b3d08a7e682db8a466bac3',
    'pinned/default':
        '4de9a37d435c690cd3bcc7679e9072437be3f9368f3fcf3317a04dd8a08a7251',
    'pinned/media':
        '075ad6de7e03796ae4c2a831db4814d3bfee9680e73928afd71df9c5b99fc6e5',
    'pinned/direct':
        'b7127fa869a24957e22b687b79313160766d0cb59d7a1fbff2a4f465218f1747',
    'pinned/can':
        'c9a21d2297b0c65d904e8bb19bbeea97e97847b2ca9ba56be118e95b63114ac1',
    'pinned/direct_can':
        '5efde4b47580123f5a2e89aef505b3d5b915bd779da40d836c90b8fa004dcab5',
}
#: the same plans with ``i2c={}``: the digests before U461
U455_DIGESTS = {
    'synth/default':
        '99ff86669d30ba7d036de70889f7939d10cf93db139de4e445b23b0bf2574ffa',
    'synth/media':
        '99ff86669d30ba7d036de70889f7939d10cf93db139de4e445b23b0bf2574ffa',
    'synth/direct':
        '72ddff0f92aec7d060eff81488a53115bae7702da3d926415c3b9bc27c11c6bd',
    'pinned/default':
        'b5132485cb6b2aaaec6e20b52adbab53b6dfd93af0e9cb8445bdd693589c43a3',
    'pinned/media':
        '1bfbfc5bd96b21f68006a8218aa0d320b9962b1d78d25b1579942f78625a74e9',
    'pinned/direct':
        '1e3742c0b2a8e24a494f44ba4e3f573256c184df3ec9ede8eb28680ef7df8656',
    'pinned/can':
        '42ae68b5af183658d697e19d748b4fc37cf4956a98ad93cbe49804a28ce97d70',
    'pinned/direct_can':
        'a18dbefddc19f99655fde5d7286095b3005b4a6205cb1f035477d6e36ea45b8b',
}


def test_pre_u446_equivalence():
    """The split DK2 prepares exactly the pre-U446 machine IR."""
    # pylint: disable=import-outside-toplevel
    import test_stm32mp157c_direct as td
    with tempfile.TemporaryDirectory(prefix='u446-') as tmp:
        d = td.direct(tmp)
        for name, src, kw in (('synth', synth.svd(),
                               {'strict_gates': False}),
                              ('pinned', svd(), {})):
            if src is None:
                print('note: no pinned SVD, only the synthetic digests')
                continue
            vs = {'default': {}, 'media': {'console': 'console',
                                           'sdcard': 'sdcard'},
                  'direct': {'direct': d}}
            if name == 'pinned':
                vs['can'] = {'can': {'fdcan1': {'bus': 'can0'},
                                     'fdcan2': {'bus': 'can0'}}}
                vs['direct_can'] = {'direct': d,
                                    'can': {'fdcan1': 'vcan0'}}
            for v, a in vs.items():
                plan = dk2.prepare_machine(src, **a, **kw)
                got = ir_digest(plan.machine)
                assert got == U461_DIGESTS[f'{name}/{v}'], (name, v)
                bare = dk2.prepare_machine(src, i2c={}, **a, **kw)
                assert ir_digest(bare.machine) == \
                    U455_DIGESTS[f'{name}/{v}'], (name, v, 'i2c={}')
                rcc = next((x for x in plan.machine.devices
                            if x.id == 'rcc'), None)
                hooks = [h.callable for h in rcc.hooks] if rcc else []
                assert hooks == (
                    ['pyqemu.machines.stm32mp157c_dk2:'
                     '_direct_rcc_construct'] if 'direct' in a else []), \
                    hooks


def _sources():
    out = [(synth.svd(), False)]
    if svd() is not None:
        out.append((svd(), True))
    return out


def test_board_is_soc():
    """dk2.machine_ir is soc_ir with the DK2's choices (D79 layering)."""
    for source, strict in _sources():
        for console, sdcard in ((None, None), ('console', 'sdcard')):
            board = dk2.machine_ir(source, strict_gates=strict,
                                   console=console, sdcard=sdcard)
            chip = soc.soc_ir(
                source, name=dk2.NAME, compatible=dk2.COMPATIBLE,
                description=board.description, ddr_size=dk2.DDR_SIZE,
                strict_gates=strict, uarts={'USART4': console},
                sdmmc={'SDMMC1': None if sdcard is None
                       else soc.SdSlot(sdcard, card='sdcard',
                                       bus='sdmmc1-sd')},
                card_detect={'SDMMC1': soc.GpioPin('GPIOB', 7,
                                                   active_low=True)},
                i2c={'I2C4': (soc.I2cDevice('stpmic1', 0x33),)},
                inputs={'user': soc.GpioPin('GPIOA', 14,
                                            active_low=True)},
                eth_mac='52:54:00:d2:00:01')
            assert _strip(board) == _strip(chip)
            assert board.name == 'stm32mp157c-dk2', board.name
            assert board.compatible == ('st,stm32mp157c-dk2',
                                        'st,stm32mp157'), board.compatible
            # the SoC's provenance is the SoC file's
            cpu = next(d for d in board.devices if d.id == 'cpu0')
            assert cpu.provenance.location == \
                'pyqemu/machines/stm32mp157.py', cpu.provenance
    # the board module re-exports the SoC layer for its callers
    for name in ('MEMORY', 'GATED', 'PORT_MEMORY', 'secure_overrides',
                 'sdmmc_node', 'uart_node', 'load_svd', 'boot_handoff',
                 'DIRECT_ETZPC_DECPROT0', 'SDCARD_TYPE', 'UART_TYPE',
                 'GpioPin', 'GPIO_TYPE', 'gpio_node', 'SDMMC_CARD_DETECT',
                 'I2cDevice', 'I2C_TYPE', 'i2c_node', 'I2C_BUS'):
        assert getattr(dk2, name) is getattr(soc, name), name
    assert dk2._direct_rcc_construct is soc.direct_rcc_construct  # noqa
    for name in dk2.__all__:
        assert hasattr(dk2, name), name


def test_soc_parameters():
    """soc_ir's board parameters: UARTs, SD slots, clocks, DDR, errors."""
    source = svd()
    strict = source is not None
    if source is None:
        source = synth.svd()
    uart = next((p.name for p in source.peripherals
                 if p.name.startswith(('USART', 'UART'))), None)
    sdmmc = next((p.name for p in source.peripherals
                  if p.name.startswith('SDMMC')), None)
    kw = {'name': 'board-x', 'ddr_size': 256 << 20,
          'strict_gates': strict, 'description': 'x'}
    plain = soc.soc_ir(source, **kw)
    assert plain.name == 'board-x' and plain.compatible == \
        ('st,stm32mp157',), plain.compatible
    devs = {d.id: d for d in plain.devices}
    assert all(d.qom_type not in (soc.UART_TYPE, soc.SDMMC_TYPE)
               for d in plain.devices)
    assert devs['cpu0'].props['cntfrq'] == soc.CNTFRQ_HZ
    mem = {m.id: m for m in plain.memory}
    assert mem['ddr'].size == 256 << 20 and 'ddr.alias3' in mem, \
        sorted(mem)
    if uart and sdmmc:
        ir = soc.soc_ir(source, uarts={uart: 'tty'},
                        sdmmc={sdmmc: soc.SdSlot('disk', card='card0',
                                                 bus='slot0')},
                        cntfrq_hz=1_000_000, hse_hz=8_000_000, **kw)
        devs = {d.id: d for d in ir.devices}
        assert devs[uart.lower()].qom_type == soc.UART_TYPE
        assert dict(devs[uart.lower()].props) == \
            {'chardev': 'tty', 'usart': False}
        assert devs[sdmmc.lower()].qom_type == soc.SDMMC_TYPE
        card = devs['card0']
        assert (card.qom_type, dict(card.props), card.bus) == \
            (soc.SDCARD_TYPE, {'drive': 'disk'}, 'slot0'), card
        assert [b.id for b in ir.buses] == ['slot0'], ir.buses
        assert devs['cpu0'].props['cntfrq'] == 1_000_000
        if 'rcc' in devs:
            assert devs['rcc'].python.init['hse_hz'] == 8_000_000
        # an empty slot: the host modelled, no card
        ir = soc.soc_ir(source, sdmmc={sdmmc: None}, **kw)
        devs = {d.id: d for d in ir.devices}
        assert devs[sdmmc.lower()].qom_type == soc.SDMMC_TYPE
        assert 'sdcard' not in devs and not ir.buses
    hosts = sorted(p.name for p in source.peripherals
                   if p.name.startswith('SDMMC'))
    if len(hosts) >= 2:
        # two slots with cards: per-host default card and bus ids
        ir = soc.soc_ir(source, sdmmc={hosts[0]: soc.SdSlot('a'),
                                       hosts[1]: soc.SdSlot('b')}, **kw)
        cards = sorted((d.id, d.bus, d.props['drive']) for d in ir.devices
                       if d.qom_type == soc.SDCARD_TYPE)
        h0, h1 = hosts[0].lower(), hosts[1].lower()
        assert cards == [(f'{h0}-card', f'{h0}-sd', 'a'),
                         (f'{h1}-card', f'{h1}-sd', 'b')], cards
    check_raises(TypeError, soc.SdSlot, 'd', card=3)
    # errors
    check_raises(ValueError, soc.soc_ir, source,
                 **{**kw, 'ddr_size': 3 << 20})
    check_raises(ValueError, soc.soc_ir, source, hse_hz=0, **kw)
    check_raises(TypeError, soc.soc_ir, source, uarts=['USART4'], **kw)
    check_raises(TypeError, soc.soc_ir, source, uarts={'USART4': 3}, **kw)
    check_raises(TypeError, soc.soc_ir, source, sdmmc={'SDMMC1': 'x'},
                 **kw)
    check_raises(TypeError, soc.SdSlot, 3)
    check_raises(TypeError, soc.soc_ir, source, name='', ddr_size=1 << 28)
    if strict:
        check_raises(SchemaError, soc.soc_ir, source,
                     uarts={'USART99': None}, **kw, text='USART99')
    else:
        # a subset SVD: a name it lacks is not modelled
        soc.soc_ir(source, uarts={'USART99': None}, **kw)
    if sdmmc in soc.SDMMC_KERNEL_CLOCKS:
        # U454: a named host whose kernel clock gate the SVD RCC lacks
        def no_gate(p):
            if p.name != 'RCC':
                return p
            regs = tuple(r for r in p.registers.registers
                         if r.name != 'RCC_MP_AHB6ENSETR')
            return dataclasses.replace(p, registers=dataclasses.replace(
                p.registers, registers=regs))
        bare = dataclasses.replace(source, peripherals=tuple(
            no_gate(p) for p in source.peripherals))
        rcc = next(d for d in soc.soc_ir(bare, **kw).devices
                   if d.id == 'rcc')
        # U472: the oscillator and timer outputs do not need AHB6ENSETR
        full = next(d for d in soc.soc_ir(source, **kw).devices
                    if d.id == 'rcc')
        assert dict(rcc.clock_out) == {
            k: v for k, v in full.clock_out.items()
            if k not in soc.SDMMC_KERNEL_CLOCKS.values()}, rcc.clock_out
        assert 'rtc_ck' in rcc.clock_out
        check_raises(SchemaError, soc.soc_ir, bare,
                     sdmmc={sdmmc: None}, **kw,
                     text=soc.SDMMC_KERNEL_CLOCKS[sdmmc])


def _card_detect(ir):
    """(link, host card-detect outputs, GPIO port impls) of ``ir``."""
    links = [(x.source, x.target, x.invert) for x in ir.irq_links
             if x.id.endswith('_card_detect')]
    outs = [(d.id, o.line) for d in ir.devices for o in d.irq_out
            if o.name == soc.SDMMC_CARD_DETECT]
    ports = {d.id: d.impl for d in ir.devices if d.id.startswith('gpio')}
    return links, outs, ports


def test_soc_card_detect():
    """U455: soc_ir card_detect wiring and its errors (GpioPin, hosts,
    ports, strict and subset SVDs)."""
    pin = soc.GpioPin('GPIOB', 7, active_low=True)
    # GpioPin checks
    for bad in ('', 3, None):
        check_raises(TypeError, soc.GpioPin, bad, 7, text='port')
    for bad in ('7', True, 7.0):
        check_raises(TypeError, soc.GpioPin, 'GPIOB', bad, text='pin')
    for bad in (-1, soc.GPIO_NUM_PINS):
        check_raises(ValueError, soc.GpioPin, 'GPIOB', bad, text='pin')
    check_raises(TypeError, soc.GpioPin, 'GPIOB', 7, active_low=1,
                 text='active_low')
    # the mapping values are GpioPins; a host must be one of sdmmc (both
    # checked before the SVD is read)
    syn = synth.svd()
    kw = {'name': 'board-x', 'ddr_size': 256 << 20, 'description': 'x'}
    check_raises(TypeError, soc.soc_ir, syn, strict_gates=False,
                 sdmmc={'SDMMC1': None},
                 card_detect={'SDMMC1': ('GPIOB', 7)}, **kw,
                 text='GpioPin')
    check_raises(TypeError, soc.soc_ir, syn, strict_gates=False,
                 card_detect=[pin], **kw)
    check_raises(SchemaError, soc.soc_ir, syn, strict_gates=False,
                 card_detect={'SDMMC1': pin}, **kw,
                 text='not an SD/MMC host')
    check_raises(SchemaError, soc.soc_ir, syn, strict_gates=False,
                 sdmmc={'SDMMC2': None}, card_detect={'SDMMC1': pin},
                 **kw, text='not an SD/MMC host')
    # a subset SVD without the host: not wired, its port stays a stub
    links, outs, ports = _card_detect(soc.soc_ir(
        syn, strict_gates=False, sdmmc={'SDMMC1': None},
        card_detect={'SDMMC1': soc.GpioPin('GPIOZ', 1)}, **kw))
    assert (links, outs, ports) == ([], [], {'gpioz': 'svd_stub'}), \
        (links, outs, ports)
    source = svd()
    if source is None:
        print('note: no pinned SVD, the card-detect port checks skipped')
        return
    # wired: the host's output on the port's pin, inverted when active
    # low; only that port becomes the C GPIO, besides the TrustZone-aware
    # GPIOZ, always the C GPIO (D90)
    for low in (True, False):
        links, outs, ports = _card_detect(soc.soc_ir(
            source, sdmmc={'SDMMC1': None},
            card_detect={'SDMMC1': soc.GpioPin('GPIOB', 7, low)}, **kw))
        assert links == [(IRQRef('sdmmc1', soc.SDMMC_CARD_DETECT, 'gpio'),
                          IRQRef('gpiob', 'pin7', 'gpio'), low)], links
        assert outs == [('sdmmc1', 'card-inserted[0]')], outs
        assert ports.pop('gpiob') == 'qom' and \
            ports.pop('gpioz') == 'qom' and \
            set(ports.values()) == {'svd_stub'}, ports
    # a port the SVD lacks: SchemaError when strict, not wired otherwise
    cd = {'SDMMC1': soc.GpioPin('GPIOQ', 1)}
    check_raises(SchemaError, soc.soc_ir, source, sdmmc={'SDMMC1': None},
                 card_detect=cd, **kw, text="'GPIOQ'")
    links, outs, ports = _card_detect(soc.soc_ir(
        source, strict_gates=False, sdmmc={'SDMMC1': None},
        card_detect=cd, **kw))
    assert (links, outs) == ([], []), (links, outs)
    assert ports.pop('gpioz') == 'qom' and \
        set(ports.values()) == {'svd_stub'}, ports
    # a host the SVD lacks: SchemaError when strict (its sdmmc name)
    check_raises(SchemaError, soc.soc_ir, source, sdmmc={'SDMMC9': None},
                 card_detect={'SDMMC9': pin}, **kw, text="'SDMMC9'")


def _i2c(ir):
    """(controllers, buses, bus devices, I2C GIC links) of ``ir``."""
    ctrl = sorted(d.id for d in ir.devices if d.qom_type == soc.I2C_TYPE)
    buses = [(b.id, b.kind, b.provider, b.local_name) for b in ir.buses
             if b.kind == 'i2c-bus']
    on_bus = sorted((d.id, d.qom_type, d.bus, d.bus_address)
                    for d in ir.devices if d.bus is not None)
    links = sorted((x.id, x.target.line) for x in ir.irq_links
                   if x.source.device in ctrl)
    return ctrl, buses, on_bus, links


def _with_irqs(source, name, irqs):
    """``source`` with peripheral ``name``'s interrupts ``irqs``."""
    return dataclasses.replace(source, peripherals=tuple(
        dataclasses.replace(p, interrupts=irqs) if p.name == name else p
        for p in source.peripherals))


def test_soc_i2c():
    """U461 (D87 D8(a)): soc_ir's i2c map, I2cDevice and their errors
    (types, addresses, ids, SVD names and interrupts, subset SVDs)."""
    pmic = soc.I2cDevice('stpmic1', 0x33)
    assert (pmic.qom_type, pmic.address, pmic.id) == ('stpmic1', 0x33, None)
    # I2cDevice checks
    for bad in ('', 3, None):
        check_raises(TypeError, soc.I2cDevice, bad, 0x33, text='qom_type')
    for bad in ('0x33', True, 51.0, None):
        check_raises(TypeError, soc.I2cDevice, 'stpmic1', bad,
                     text='address')
    for bad in (-1, 0, 0x07, 0x78, 0x7F, 0x80, 0x133):
        check_raises(ValueError, soc.I2cDevice, 'stpmic1', bad,
                     text='7-bit')
    for good in (0x08, 0x77):
        soc.I2cDevice('stpmic1', good)
    for bad in ('', 3):
        check_raises(TypeError, soc.I2cDevice, 'stpmic1', 0x33, id=bad,
                     text='id')
    syn = synth.svd()
    kw = {'name': 'board-x', 'ddr_size': 256 << 20, 'description': 'x'}
    # the map's shape, checked before the SVD is read
    for bad in (['I2C4'], {'I2C4': pmic}, {'I2C4': 'stpmic1'},
                {'I2C4': ('stpmic1', 0x33)}, {'I2C4': {pmic}},
                {4: (pmic,)}):
        check_raises(TypeError, soc.soc_ir, syn, strict_gates=False,
                     i2c=bad, **kw)
    check_raises(ValueError, soc.soc_ir, syn, strict_gates=False,
                 i2c={'I2C4': (pmic, soc.I2cDevice('x', 0x33, id='y'))},
                 **kw, text='address 0x33')
    check_raises(SchemaError, soc.soc_ir, syn, strict_gates=False,
                 i2c={'I2C4': (pmic, soc.I2cDevice('stpmic1', 0x34))},
                 **kw, text="'i2c4-stpmic1'")
    check_raises(SchemaError, soc.soc_ir, syn, strict_gates=False,
                 i2c={'I2C4': (soc.I2cDevice('stpmic1', 0x34, id='i2c4'),)},
                 **kw, text="'i2c4'")
    # a peripheral named by two board maps
    check_raises(SchemaError, soc.soc_ir, syn, strict_gates=False,
                 uarts={'I2C4': None}, i2c={'I2C4': ()}, **kw,
                 text='also named by uarts')
    # ... and a card-detect port named as a UART too
    check_raises(SchemaError, soc.soc_ir, syn, strict_gates=False,
                 uarts={'GPIOB': None}, sdmmc={'SDMMC1': None},
                 card_detect={'SDMMC1': soc.GpioPin('GPIOB', 7)}, **kw,
                 text="card_detect: 'GPIOB' is also named by uarts")
    # an I2cDevice id clashing with a SoC device id or another
    # controller's device: soc_ir builds the IR, prepare's duplicate id
    # check refuses it
    for clash in ({'I2C4': (soc.I2cDevice('stpmic1', 0x33, id='gic'),)},
                  {'I2C4': (soc.I2cDevice('stpmic1', 0x33, id='rcc'),)}):
        ir = soc.soc_ir(syn, strict_gates=False, i2c=clash, **kw)
        check_raises(DuplicateNameError, prepare, ir,
                     text='duplicate id')
    # none: every I2C an SVD stub, no bus
    assert _i2c(soc.soc_ir(syn, strict_gates=False, **kw)) == \
        ([], [], [], [])
    # a controller alone (None or empty): no bus node; its one IRQ on
    # I2C4_EVT (SPI 95), I2C4_ERR (SPI 96) unwired (debt qemu:U465)
    for devs in (None, (), []):
        ir = soc.soc_ir(syn, strict_gates=False, i2c={'I2C4': devs}, **kw)
        assert _i2c(ir) == (['i2c4'], [], [], [('i2c4_irq', 95)]), \
            _i2c(ir)
    # with the STPMIC1, and a second device with its own id
    ir = soc.soc_ir(syn, strict_gates=False, i2c={'I2C4': [
        pmic, soc.I2cDevice('at24c-eeprom', 0x50, id='eeprom')]}, **kw)
    assert _i2c(ir) == (
        ['i2c4'], [('i2c4-i2c', 'i2c-bus', 'i2c4', soc.I2C_BUS)],
        [('eeprom', 'at24c-eeprom', 'i2c4-i2c', 0x50),
         ('i2c4-stpmic1', 'stpmic1', 'i2c4-i2c', 0x33)],
        [('i2c4_irq', 95)]), _i2c(ir)
    ctrl = next(d for d in ir.devices if d.id == 'i2c4')
    assert [(x.base, x.size) for x in ctrl.mmio] == \
        [(0x5C00_2000, soc.I2C_MMIO_SIZE)], ctrl.mmio
    # i2c_node's own bus id
    nodes, buses, _links = soc.i2c_node(
        next(p for p in syn.peripherals if p.name == 'I2C4'), 'gic', 224,
        devices=(pmic,), bus='pmic-bus')
    assert [b.id for b in buses] == ['pmic-bus'] and \
        nodes[1].bus == 'pmic-bus', (nodes, buses)
    # the SVD interrupt: I2C4_EVT required (SchemaError without it), and
    # a GIC SPI
    no_evt = _with_irqs(syn, 'I2C4', tuple(
        i for i in next(p for p in syn.peripherals
                        if p.name == 'I2C4').interrupts
        if i.name != 'I2C4_EVT'))
    check_raises(SchemaError, soc.soc_ir, no_evt, strict_gates=False,
                 i2c={'I2C4': (pmic,)}, **kw, text='I2C4_EVT')
    i2c4 = next(p for p in syn.peripherals if p.name == 'I2C4')
    big = _with_irqs(syn, 'I2C4', tuple(
        dataclasses.replace(i, value=300) if i.name == 'I2C4_EVT' else i
        for i in i2c4.interrupts))
    check_raises(SchemaError, soc.soc_ir, big, strict_gates=False,
                 i2c={'I2C4': (pmic,)}, **kw, text='not a GIC SPI')
    # a subset SVD: a controller it lacks is not modelled
    ir = soc.soc_ir(syn, strict_gates=False,
                    i2c={'I2C1': (soc.I2cDevice('stpmic1', 0x33,
                                                id='pmic1'),)}, **kw)
    assert _i2c(ir) == ([], [], [], []), _i2c(ir)
    source = svd()
    if source is None:
        print('note: no pinned SVD, the strict I2C checks skipped')
        return
    # strict: a name the SVD lacks is SchemaError
    check_raises(SchemaError, soc.soc_ir, source, i2c={'I2C9': ()}, **kw,
                 text="'I2C9'")
    # another controller: I2C1 on SPI 31 (I2C1_EVT), the others stubs
    ir = soc.soc_ir(source, i2c={'I2C1': (soc.I2cDevice(
        'stpmic1', 0x33, id='pmic1'),)}, **kw)
    assert _i2c(ir) == (
        ['i2c1'], [('i2c1-i2c', 'i2c-bus', 'i2c1', 'i2c')],
        [('pmic1', 'stpmic1', 'i2c1-i2c', 0x33)], [('i2c1_irq', 31)]), \
        _i2c(ir)
    stubs = {d.id: d.impl for d in ir.devices
             if d.id in ('i2c2', 'i2c3', 'i2c4', 'i2c5', 'i2c6')}
    assert set(stubs.values()) == {'svd_stub'} and len(stubs) == 5, stubs
    # the DK2: I2C4 with the STPMIC1 by default, none with i2c={}
    assert _i2c(dk2.machine_ir(source)) == (
        ['i2c4'], [(dk2.PMIC_BUS, 'i2c-bus', 'i2c4', 'i2c')],
        [(dk2.PMIC_ID, 'stpmic1', dk2.PMIC_BUS, 0x33)],
        [('i2c4_irq', 95)])
    assert _i2c(dk2.machine_ir(source, i2c={})) == ([], [], [], [])
    assert _i2c(dk2.machine_ir(source, i2c=None)) == ([], [], [], [])
    assert _i2c(dk2.prepare_machine(source, i2c=None).machine) == \
        ([], [], [], [])
    assert dict(dk2.BOARD_I2C) == {'I2C4': (dk2.PMIC,)}


def test_firmware_load_spec():
    """FirmwareLoad and the board argument checks before the machine."""
    spec = fw.FirmwareLoad.from_value({'target': 'secure', 'path': 'a',
                                       'format': 'raw', 'address': 4})
    assert spec.kwargs() == {'format': 'raw', 'address': 4, 'offset': 0,
                             'size': None, 'load_address_offset': 0,
                             'partition': None}, spec.kwargs()
    assert fw.FirmwareLoad.from_value(spec) is spec
    check_raises(TypeError, fw.FirmwareLoad.from_value, {'target': 'x'})
    check_raises(TypeError, fw.FirmwareLoad.from_value,
                 {'target': 'x', 'path': 'p', 'format': 'raw', 'bad': 1})
    check_raises(TypeError, fw.FirmwareLoad.from_value, 'secure')
    one = {'target': 'sdcard', 'path': 'p', 'format': 'raw', 'address': 0}
    # checked before the machine (None here) is touched
    check_raises(ValueError, dk2.construct, None, firmware=[one],
                 text='needs sdcard=')
    check_raises(ValueError, dk2.build, None,
                 firmware=[{**one, 'target': 'flash'}], text="'flash'")
    check_raises(TypeError, dk2.construct, None, firmware='secure')
    check_raises(TypeError, dk2.construct, None, firmware=[{'x': 1}])
    check_raises(TypeError, dk2.construct, None, console={'path': 'x'})
    check_raises(TypeError, dk2.construct, None, sdcard={})
    check_raises(TypeError, dk2.construct, None,
                 sdcard={'generate': 'yes'})
    check_raises(ValueError, dk2.construct, None,
                 sdcard={'generate': {}, 'format': 'raw'})
    # the mask-ROM target (D87 D6) is a board target without sdcard=:
    # accepted by the checks (the None machine then fails the build)
    rom = {'target': 'rom', 'path': 'p', 'format': 'stm32-v1'}
    _c, _d, _g, loads = dk2._check_args(None, None, [rom])  # noqa
    assert loads == (fw.FirmwareLoad('rom', 'p', 'stm32-v1'),), loads
    check_raises(ValueError, dk2.build, None,
                 firmware=[{**rom, 'target': 'flash'}], text='rom')


class FakeRomLoader(fw.MaskRomLoader):
    """A `MaskRomLoader` recording its handoffs."""

    formats = ('img-a', 'img-b')

    def __init__(self, result=None):
        self.calls = []
        self.result = result

    def handoff(self, data, *, format, path):
        # pylint: disable=redefined-builtin
        self.calls.append((data, format, path))
        if self.result is not None:
            return self.result
        return fw.MaskRomHandoff(format, ((0, 0x20), (0x1000, 0x1000 +
                                                      len(data))), 0x1004)


def test_mask_rom_target():
    """MaskRomTarget: argument and format refusals, Loaded, ranges."""
    loader = FakeRomLoader()
    t = fw.MaskRomTarget('rom', loader)
    assert (t.name, t.kind, t.formats, t.loader) == \
        ('rom', 'mask-rom', ('img-a', 'img-b'), loader)
    assert 'MaskRomTarget' in fw.__all__ and 'MaskRomLoader' in fw.__all__
    with tempfile.TemporaryDirectory(prefix='u460-') as tmp:
        path = str(Path(tmp, 'fsbl.img'))
        Path(path).write_bytes(b'0123456789abcdef')
        bad = (
            (ValueError, {'format': 'raw'}, "not 'raw'"),
            (TypeError, {'format': 1}, 'format'),
            (ValueError, {'format': 'img-a', 'address': 0}, 'address'),
            (TypeError, {'format': 'img-a', 'address': '0'}, 'address'),
            (ValueError, {'format': 'img-a', 'partition': 'fsbl1'},
             'partition'),
            (ValueError, {'format': 'img-a', 'load_address_offset': 4},
             'load_address_offset'),
            (ValueError, {'format': 'img-a', 'offset': -1}, 'negative'),
            (ValueError, {'format': 'img-a', 'offset': 17}, 'outside'),
            (ValueError, {'format': 'img-a', 'offset': 16}, 'nothing'),
            (ValueError, {'format': 'img-a', 'size': 0}, 'empty'),
            (ValueError, {'format': 'img-a', 'offset': 8, 'size': 9},
             'past the end'),
            (TypeError, {'format': 'img-a', 'size': True}, 'size'),
        )
        for exc, kw, text in bad:
            check_raises(exc, t.load, path, **kw, text=text)
        check_raises(TypeError, t.load, path.encode(), format='img-a')
        check_raises(ValueError, t.load, '', format='img-a')
        check_raises(FileNotFoundError, t.load, path + '.missing',
                     format='img-a')
        assert not loader.calls
        r = t.load(Path(path), format='img-b', offset=4, size=8)
        assert loader.calls == [(b'456789ab', 'img-b', path)], loader.calls
        assert r == fw.Loaded('rom', 'mask-rom', 'img-b', path, 0, 0x1008,
                              0x28, 0x1004), r
        # a loader returning no ranges is a programming error
        t2 = fw.MaskRomTarget('rom', FakeRomLoader(
            fw.MaskRomHandoff('img-a', (), None)))
        check_raises(TypeError, t2.load, path, format='img-a',
                     text='MaskRomHandoff')
        t3 = fw.MaskRomTarget('rom', FakeRomLoader(
            fw.MaskRomHandoff('img-a', ((4, 4),), None)))
        check_raises(TypeError, t3.load, path, format='img-a')
    # the loader needs formats and handoff
    for bad_loader in (object(), type('L', (), {'formats': (),
                                                'handoff': len})(),
                       type('L', (), {'formats': ['x'],
                                      'handoff': len})()):
        check_raises(TypeError, fw.MaskRomTarget, 'rom', bad_loader)
    b = fw.Board('b', type('C', (), {'plan': type('P', (), {
        'direct_boot': None})()})(), targets={'rom': t})
    assert b.load('rom', __file__, format='img-a',
                  size=4).kind == 'mask-rom'


class MemDrive:
    """An in-memory stand-in for `pyqemu.board.Drive`."""

    def __init__(self, data):
        self.data = bytearray(data)
        self.path = '/nonexistent/mem.qcow2'
        self.writes = 0

    @property
    def size(self):
        return len(self.data)

    def read(self, offset, size):
        assert offset + size <= len(self.data)
        return bytes(self.data[offset:offset + size])

    def write(self, offset, data):
        assert offset + len(data) <= len(self.data)
        self.writes += 1
        self.data[offset:offset + len(data)] = data


def gpt_card():
    """The 16 MiB GPT card of test_media.small_layout, GPT only."""
    layout = tm.small_layout()
    raw = bytearray(layout.size)
    for off, data in media.gpt_regions(layout):
        raw[off:off + len(data)] = data
    return layout, raw


def test_media_target():
    """MediaTarget: GPT partitions, raw loads, every refusal."""
    layout, raw = gpt_card()
    drive = MemDrive(raw)
    t = fw.MediaTarget('sdcard', drive)
    assert (t.name, t.kind, t.size, t.image) == ('sdcard', 'media',
                                                 16 * MIB, None)
    parts = t.partitions()
    assert list(parts) == ['fsbl1', 'data', 'empty'], parts
    want = {p.name: (p.offset, p.size) for p in layout.partitions}
    assert {k: (v.offset, v.size) for k, v in parts.items()} == want
    assert parts['data'].guid == 'e91c4e10-16e6-4c0e-bd0e-77becf4a3582'
    assert parts['data'].type_guid == tm.LINUX, parts['data']
    with tempfile.TemporaryDirectory(prefix='u446-') as tmp:
        f = write_inputs(tmp)
        # into a partition, at an offset inside it, part of the file
        r = t.load(f['card.bin'], format='raw', partition='empty',
                   address=0x200, offset=17, size=3 * 512)
        base = parts['empty'].offset + 0x200
        assert r == fw.Loaded('sdcard', 'media', 'raw', f['card.bin'],
                              base, base + 3 * 512, 3 * 512, None), r
        assert drive.read(base, 3 * 512) == CARD_BLOB[17:], 'content'
        # at a byte address of the medium, the whole file
        r = t.load(f['card.bin'], format='raw', address=0x100000 - 0x800)
        assert (r.low, r.size) == (0x100000 - 0x800, len(CARD_BLOB)), r
        assert drive.read(r.low, r.size) == CARD_BLOB
        n = drive.writes
        for kw, exc, text in (
                ({'format': 'elf', 'partition': 'data'}, ValueError,
                 'raw images'),
                ({'format': 'raw', 'partition': 'data',
                  'load_address_offset': 4}, ValueError,
                 'load_address_offset'),
                ({'format': 'raw'}, ValueError, 'address'),
                ({'format': 'raw', 'partition': 'nope'}, ValueError,
                 'fsbl1, data, empty'),
                ({'format': 'raw', 'partition': 'empty',
                  'address': 0x100000 - 0x100}, ValueError,
                 "partition 'empty'"),
                ({'format': 'raw', 'address': 16 * MIB - 4}, ValueError,
                 'the medium'),
                ({'format': 'raw', 'address': 0, 'offset': 1 << 20},
                 ValueError, 'outside the file'),
                ({'format': 'raw', 'address': 0, 'size': 1 << 20},
                 ValueError, 'past the end of'),
                ({'format': 'raw', 'address': -1}, ValueError,
                 'negative'),
                ({'format': 'raw', 'address': 0, 'size': 0}, ValueError,
                 'empty'),
                ({'format': 'raw', 'address': True}, TypeError, 'address'),
                ({'format': 'raw', 'partition': 3}, TypeError,
                 'partition')):
            check_raises(exc, t.load, f['card.bin'], text=text, **kw)
        check_raises(ValueError, t.load, f['empty.bin'], format='raw',
                     address=0, text='nothing to load')
        check_raises(FileNotFoundError, t.load, f['card.bin'] + '.x',
                     format='raw', address=0)
        assert drive.writes == n, 'a refused load wrote'
    # no GPT, or a corrupted one
    check_raises(media.MediaError, fw.MediaTarget('m', MemDrive(
        bytes(MIB))).partitions, text='no GPT')
    bad = bytearray(raw)
    bad[512 + 32] ^= 1
    check_raises(media.MediaError, fw.MediaTarget('m', MemDrive(
        bad)).partitions, text='header CRC')
    bad = bytearray(raw)
    bad[1024 + 60] ^= 1
    check_raises(media.MediaError, fw.MediaTarget('m', MemDrive(
        bad)).partitions, text='entry array CRC')
    # a valid GPT whose last entry ('empty', to 7 MiB) is past the end
    # of a 6 MiB medium: refused before any read past it or any write
    short = MemDrive(raw[:6 * MIB])
    t = fw.MediaTarget('m', short)
    check_raises(media.MediaError, t.partitions, text='past the end')
    with tempfile.TemporaryDirectory(prefix='u446-') as tmp:
        f = write_inputs(tmp)
        check_raises(media.MediaError, t.load, f['card.bin'],
                     format='raw', partition='data', text='past the end')
    assert short.writes == 0
    # an entry array outside the medium (LBA field patched, CRCs redone)
    check_raises(media.MediaError, fw.MediaTarget('m', MemDrive(
        regpt(raw, lba=0x10_0000))).partitions, text='entry array')
    check_raises(media.MediaError, fw.MediaTarget('m', MemDrive(
        bytes(512))).partitions, text='no GPT')
    # unnamed entries: '#<index>', distinct
    parts = fw.MediaTarget('m', MemDrive(regpt(raw, unname=(0, 1)))) \
        .partitions()
    assert list(parts) == ['#0', '#1', 'empty'], list(parts)
    assert parts['#1'].offset == 0x100000, parts['#1']


def regpt(raw, lba=None, unname=()):
    """``raw`` (a card with a primary GPT) with its entry array LBA set
    to ``lba`` and/or the names of entries ``unname`` cleared, the entry
    and header CRC32s recomputed."""
    out = bytearray(raw)
    hdr = 512
    elba, count, esize = struct.unpack_from('<QII', out, hdr + 72)
    table = elba * 512
    for i in unname:
        out[table + i * esize + 56:table + i * esize + 128] = bytes(72)
    struct.pack_into('<I', out, hdr + 88,
                     zlib.crc32(out[table:table + count * esize]))
    if lba is not None:
        struct.pack_into('<Q', out, hdr + 72, lba)
    hsize = struct.unpack_from('<I', out, hdr + 12)[0]
    struct.pack_into('<I', out, hdr + 16, 0)
    struct.pack_into('<I', out, hdr + 16,
                     zlib.crc32(out[hdr:hdr + hsize]))
    return bytes(out)


def test_memory_target_and_board():
    """MemoryTarget refuses a partition; Board's target lookup."""
    class FakeMachine:
        calls = []

        def load(self, view, path, **kw):
            self.calls.append((view, path, kw))
            from pyqemu.board import LoadedImage  # noqa  pylint: disable=C0415
            return LoadedImage('raw', path, '/machine/v', 4, 8, 4, None)

    m = FakeMachine()
    t = fw.MemoryTarget(m, 'secure', 'VIEW')
    check_raises(ValueError, t.load, 'x', format='raw', address=0,
                 partition='p', text='no partition')
    assert not m.calls
    r = t.load('x', format='raw', address=4)
    assert r == fw.Loaded('secure', 'memory', 'raw', 'x', 4, 8, 4, None)
    assert m.calls[0][0] == 'VIEW'

    class Plan:
        direct_boot = None

    class Cons:
        plan = Plan()
        machine = m
        devices = {'cpu0': 'CPU'}

    b = fw.Board('b', Cons(), targets={'secure': t})
    assert (b.mode, b.supports_direct, b.devices, b.machine) == \
        ('full', False, {'cpu0': 'CPU'}, m)
    check_raises(ValueError, b.target, 'nope', text='has secure')
    check_raises(ValueError, fw.Board, 'b', Cons(), targets={'x': t})
    Plan.direct_boot = object()
    check_raises(ValueError, fw.Board, 'b', Cons(), targets={},
                 text='no direct boot')
    assert fw.Board('b', Cons(), targets={},
                    supports_direct=True).mode == 'direct'


# --- machine scenarios -----------------------------------------------------

def _svd_arg():
    return os.environ.get(tm.SVD_ENV, '')


def scenario_full(tmp, source):
    """
    The DK2 full boot through the board: a raw blob and an ELF into the
    secure view's boot ROM (FirmwareLoad list and Dk2Board.load), a raw
    image into a GPT partition of the SD card, the console chardev.
    """
    # pylint: disable=import-outside-toplevel
    from pyqemu.board import Machine
    from pyqemu.peripheral import Attrs
    f = write_inputs(tmp)
    out = {}
    held = {}

    def build(m):
        cache, _e = tm.make_cache(tmp)
        im = media.generate_media(m, tm.small_layout(), cache,
                                  directory=Path(tmp) / 'media')
        board = dk2.construct(
            m, svd=dk2.load_svd(local=source or None),
            console={'kind': 'file', 'path': str(Path(tmp, 'con.log'))},
            sdcard={'path': str(im.path), 'snapshot': True},
            firmware=[{'target': 'secure', 'path': f['rom.bin'],
                       'format': 'raw', 'address': ROM_BLOB_AT,
                       'offset': 4, 'size': len(ROM_BLOB)}])
        held['board'] = board
        r = board.secure.load(f['fw.elf'], format='elf',
                              load_address_offset=ELF_OFFSET)
        out['elf'] = list(r)
        r = board.load('sdcard', f['card.bin'], format='raw',
                       partition='empty', address=0x400)
        out['card'] = list(r)
        out['mode'] = board.mode
        out['targets'] = sorted((k, t.kind)
                                for k, t in board.targets.items())
        out['console'] = board.console is m.chardevs['console']
        out['drive'] = board.sdcard.drive is m.drives['sdcard']
        out['snapshot'] = board.sdcard.drive.snapshot
        out['image'] = board.sdcard.image is None
        out['parts'] = sorted(board.sdcard.partitions())
        out['sdmmc1'] = board.devices['sdmmc1'].type
        out['secure_view'] = board.secure.view is \
            board.construction.views['secure']
        # errors in the hook
        out['err_target'] = tm.err(board.load, 'flash', f['rom.bin'],
                                   format='raw', address=0)
        out['err_mem_part'] = tm.err(board.system.load, f['rom.bin'],
                                     format='raw', address=0,
                                     partition='fsbl1')
        out['err_media_elf'] = tm.err(board.sdcard.load, f['fw.elf'],
                                      format='elf', partition='data')
        out['err_part'] = tm.err(board.sdcard.load, f['card.bin'],
                                 format='raw', partition='nope')

    S = Attrs(secure=True)
    with Machine.local('arm', build, cpus=2) as m:
        board = held.pop('board')
        sec = board.secure.view
        out['rom'] = sec.read(ROM_BLOB_AT, len(ROM_BLOB), attrs=S) == \
            ROM_BLOB
        out['rom_elf'] = sec.read(0x100 + ELF_OFFSET, len(ELF_SEG),
                                  attrs=S) == ELF_SEG
        # the boot ROM is secure-only: not in the system memory
        out['rom_system'] = tm.err(m.memory.read, ROM_BLOB_AT, 4)
        # the card through the SDMMC1 host (D84) and the media target
        parts = board.sdcard.partitions()
        lba = (parts['empty'].offset + 0x400) // 512
        tm.dk2_kclk_on(m.memory)
        host = tm.SdHost(m.memory, tm.SDMMC1)
        out['sd_read'] = host.read(lba) == CARD_BLOB[:512]
        out['sd_media'] = board.sdcard.read(lba * 512, len(CARD_BLOB)) == \
            CARD_BLOB
        # after the hook: a memory load is refused, a media load is not
        out['late_mem'] = tm.err(board.secure.load, f['rom.bin'],
                                 format='raw', address=0x8000)
        r = board.sdcard.load(f['card.bin'], format='raw',
                              partition='data', size=512)
        out['late_media'] = host.read(r.low // 512) == CARD_BLOB[:512]
        m.reset()
        out['rom_reset'] = sec.read(ROM_BLOB_AT, len(ROM_BLOB),
                                    attrs=S) == ROM_BLOB
        out['repr'] = repr(board)
    return out


def test_full_boot():
    """Full boot through the board: secure view, SD media, console."""
    with tempfile.TemporaryDirectory(prefix='u446-') as tmp:
        out = run_scenario('full', tmp, _svd_arg())
    part = 0x600000 + 0x400    # small_layout's 'empty' + 0x400
    assert out['card'] == ['sdcard', 'media', 'raw',
                           str(Path(tmp, 'card.bin')), part,
                           part + len(CARD_BLOB), len(CARD_BLOB), None], out
    elf_at = 0x100 + ELF_OFFSET
    assert out['elf'] == ['secure', 'memory', 'elf',
                          str(Path(tmp, 'fw.elf')), elf_at,
                          elf_at + len(ELF_SEG), len(ELF_SEG),
                          0x104 + ELF_OFFSET], out
    want = {
        'mode': 'full',
        'targets': [['nonsecure', 'memory'], ['rom', 'mask-rom'],
                    ['sdcard', 'media'], ['secure', 'memory'],
                    ['system', 'memory']],
        'console': True, 'drive': True, 'snapshot': True, 'image': True,
        'parts': ['data', 'empty', 'fsbl1'], 'sdmmc1': dk2.SDMMC_TYPE,
        'secure_view': True,
        'err_target': 'ValueError', 'err_mem_part': 'ValueError',
        'err_media_elf': 'ValueError', 'err_part': 'ValueError',
        'rom': True, 'rom_elf': True, 'sd_read': True, 'sd_media': True,
        'late_mem': 'RuntimeError', 'late_media': True, 'rom_reset': True,
        'repr': '<Dk2Board stm32mp157c-dk2 full>',
    }
    got = {k: out[k] for k in want}
    assert got == want, got
    assert out['rom_system'] != 'none', out['rom_system']


test_full_boot.machine = True
test_full_boot.skip = _skip_svd


def scenario_direct(tmp, source):
    """The direct boot through the board API, plus a full-mode load."""
    # pylint: disable=import-outside-toplevel
    import test_stm32mp157c_direct as td
    from pyqemu.board import Machine
    f = write_inputs(tmp)
    d = td.direct(tmp)
    out = {}
    held = {}

    def build(m):
        board = dk2.construct(
            m, svd=dk2.load_svd(local=source or None), direct=d,
            firmware=[fw.FirmwareLoad('system', f['retram.bin'], 'raw',
                                      address=RETRAM)])
        held['board'] = board
        out['mode'] = board.mode
        out['sdcard'] = board.sdcard is None and board.console is None
        out['targets'] = sorted(board.targets)
        # a full-mode load over the direct boot's initrd (D79 both
        # modes): through the non-secure view, which in the direct
        # variant shows the system memory
        r = board.nonsecure.load(f['retram.bin'], format='raw',
                                 address=board.direct_boot.initrd_address +
                                 OVERLAP_AT)
        out['nonsecure'] = [r.target, r.kind, r.size]

    def which(m, p):
        got = m.memory.read(p.initrd_address + OVERLAP_AT,
                            len(RETRAM_BLOB))
        if got == RETRAM_BLOB:
            return 'firmware'
        if got == INITRD[OVERLAP_AT:OVERLAP_AT + len(RETRAM_BLOB)]:
            return 'direct'
        return 'other'

    with Machine.local('arm', build, cpus=2) as m:
        board = held.pop('board')
        p = board.direct_boot
        with open(d.kernel, 'rb') as fh:
            kernel = fh.read()
        out['kernel'] = m.memory.read(p.kernel_address, len(kernel)) == \
            kernel
        out['dtb'] = m.memory.read(p.dtb_address, len(p.dtb)) == p.dtb
        out['retram'] = m.memory.read(RETRAM, len(RETRAM_BLOB)) == \
            RETRAM_BLOB
        out['entry'] = p.entry == p.kernel_address
        out['overlap'] = which(m, p)
        m.reset()
        out['overlap_reset'] = which(m, p)
    return out


def test_direct_boot():
    """Direct boot (D69) through the board, with a full-mode load."""
    with tempfile.TemporaryDirectory(prefix='u446-') as tmp:
        out = run_scenario('direct', tmp, _svd_arg())
    assert out == {'mode': 'direct', 'sdcard': True,
                   'targets': ['nonsecure', 'rom', 'secure', 'system'],
                   'nonsecure': ['nonsecure', 'memory', len(RETRAM_BLOB)],
                   'kernel': True, 'dtb': True, 'retram': True,
                   'entry': True,
                   # not refused; the full-mode load's bytes win over the
                   # direct boot's initrd, at ready and after a reset
                   'overlap': 'firmware', 'overlap_reset': 'firmware'}, out


test_direct_boot.machine = True
test_direct_boot.skip = _skip_svd


def scenario_bad_firmware(tmp, source):
    """
    construct(firmware=[...]) whose second load names a missing file:
    the loads run after the lowering, so the build fails there and
    Machine.local raises the extension's ConstructionError with the
    load's error as its cause; the first load's target was reached.
    """
    # pylint: disable=import-outside-toplevel
    from pyqemu.board import Machine
    f = write_inputs(tmp)
    out = {'lowered': False}

    def build(m):
        orig = dk2.construct_from_ir

        def lowered(*a, **kw):
            c = orig(*a, **kw)
            out['lowered'] = True
            return c

        dk2.construct_from_ir = lowered
        try:
            dk2.construct(
                m, svd=dk2.load_svd(local=source or None),
                firmware=[{'target': 'secure', 'path': f['rom.bin'],
                           'format': 'raw', 'address': ROM_BLOB_AT},
                          {'target': 'secure',
                           'path': f['rom.bin'] + '.missing',
                           'format': 'raw', 'address': 0x8000}])
        finally:
            dk2.construct_from_ir = orig

    try:
        with Machine.local('arm', build, cpus=2):
            out['error'] = None
    except Exception as e:  # pylint: disable=broad-except
        out['error'] = type(e).__name__
        out['cause'] = type(e.__cause__).__name__
        out['message'] = 'missing' in str(e.__cause__)
    return out


def test_bad_firmware():
    """A failing firmware= load fails the construction after lowering."""
    with tempfile.TemporaryDirectory(prefix='u446-') as tmp:
        out = run_scenario('bad_firmware', tmp, _svd_arg())
    assert out == {'lowered': True, 'error': 'ConstructionError',
                   'cause': 'FileNotFoundError', 'message': True}, out


test_bad_firmware.machine = True
test_bad_firmware.skip = _skip_svd


#: the synthetic FSBL of the mask-ROM scenario: an STM32 v1 image
#: whose payload loads at 0x2FFC2500 and starts at 0x2FFC2504
ROM_PAYLOAD = bytes((i * 5 + 3) & 0xff for i in range(0x40))
ROM_LOAD = 0x2FFC2500
#: the second image of the scenario (same size, other bytes)
ROM_PAYLOAD2 = bytes((i * 11 + 7) & 0xff for i in range(0x40))


def stm32_image(payload, load=ROM_LOAD, entry=ROM_LOAD + 4):
    """An STM32 header v1 image (test_stm32mp1_boot.make_image)."""
    import test_stm32mp1_boot as tb  # pylint: disable=C0415
    return tb.make_image(payload, load_address=load, entry=entry)


def _stub_path():
    return os.path.join(PKGDIR or '', 'machines', 'stm32mp1_rom_stub.bin')


def _skip_rom():
    if not os.path.isfile(_stub_path()):
        return f'the ROM stub {_stub_path()} is not built'
    return _skip_svd()


def scenario_rom(tmp, source):
    """
    The DK2 mask-ROM target (D87 D6; reloaded at every reset since
    U472, D89 2A).  Dk2Board.rom.load of a synthetic STM32 v1 image in
    the hook hands it over with the DK2's SD BOOT_CONTEXT (the Loaded
    record); its stub, context and image are checked at machine-ready.
    The guest-side copies are then dirtied (secure debug writes) and a
    system reset restores all three: they are ROM blobs.  A load on the
    ready machine is refused (no ROM blob after the hook).
    """
    # pylint: disable=import-outside-toplevel
    from pyqemu.board import Machine
    from pyqemu.machines import stm32mp1_boot as boot
    from pyqemu.peripheral import Attrs
    img = Path(tmp, 'fsbl.stm32')
    img.write_bytes(stm32_image(ROM_PAYLOAD))
    img2 = Path(tmp, 'fsbl2.stm32')
    img2.write_bytes(stm32_image(ROM_PAYLOAD2, entry=ROM_LOAD + 8))
    out = {}
    held = {}

    def build(m):
        board = dk2.construct(m, svd=dk2.load_svd(local=source or None))
        held['board'] = board
        out['rom_is'] = board.rom is board.target('rom')
        # refused before any write
        out['err_fmt'] = tm.err(board.rom.load, img2, format='raw')
        out['err_addr'] = tm.err(board.load, 'rom', img2,
                                 format='stm32-v1', address=0)
        out['loaded'] = list(board.rom.load(img2, format='stm32-v1'))

    S = Attrs(secure=True)
    D = Attrs(secure=True, debug=True)

    def state(sec, stub, entry, image):
        return {
            'stub': sec.read(0, len(stub), attrs=S) ==
            boot.patch_rom_stub(stub, entry),
            'ctx': sec.read(boot.BOOT_API_CONTEXT_ADDR, 160, attrs=S) ==
            dk2.BOOT_CONTEXT,
            'image': sec.read(ROM_LOAD - 256, len(image), attrs=S) ==
            image}

    with Machine.local('arm', build, cpus=2) as m:
        board = held.pop('board')
        sec = board.secure.view
        stub = Path(boot.default_stub_path()).read_bytes()
        out['stub_len'] = len(stub)
        image = stm32_image(ROM_PAYLOAD2, entry=ROM_LOAD + 8)
        out['ready'] = state(sec, stub, ROM_LOAD + 8, image)
        # dirty the three copies, then a system reset reloads them
        for addr in (0, boot.BOOT_API_CONTEXT_ADDR, ROM_LOAD):
            sec.write(addr, b'\xde\xad\xbe\xef', attrs=D)
        out['dirty'] = state(sec, stub, ROM_LOAD + 8, image)
        m.reset()
        out['reset'] = state(sec, stub, ROM_LOAD + 8, image)
        # no ROM blob once the machine is created
        out['late'] = tm.err(board.rom.load, img, format='stm32-v1')
    return out


def test_rom_target():
    """The DK2 'rom' target: Dk2Board.rom.load, reloaded at a reset."""
    with tempfile.TemporaryDirectory(prefix='u460-') as tmp:
        out = run_scenario('rom', tmp, _svd_arg())
    n = out.pop('stub_len')
    size = 256 + len(ROM_PAYLOAD2)
    ok = {'stub': True, 'ctx': True, 'image': True}
    assert out == {
        'rom_is': True, 'err_fmt': 'ValueError', 'err_addr': 'ValueError',
        # low/high span the stub at 0 to the image end (gaps included);
        # size is the bytes loaded: stub + context + image
        'loaded': ['rom', 'mask-rom', 'stm32-v1',
                   str(Path(tmp, 'fsbl2.stm32')), 0, ROM_LOAD - 256 + size,
                   n + 160 + size, ROM_LOAD + 8],
        'ready': ok,
        # the debug writes changed all three (a debug write reaches the
        # boot ROM too), the reset restored them
        'dirty': {'stub': False, 'ctx': False, 'image': False},
        'reset': ok, 'late': 'RuntimeError'}, out


test_rom_target.machine = True
test_rom_target.skip = _skip_rom


def scenario_generate(tmp, source):
    """
    construct(sdcard={'generate': {...}}) without the real OpenSTLinux
    members: dk2.generate_sdcard (looked up by construct at call time)
    is replaced by the synthetic card of test_media, so the generate
    branch, the MediaImage on the media target and a fresh-run snapshot
    run in the default suite.
    """
    # pylint: disable=import-outside-toplevel
    from pyqemu.board import Machine
    f = write_inputs(tmp)
    out = {}
    held = {}
    calls = []

    def fake_generate_sdcard(m, *, directory=None, regenerate=False,
                             size=None, local=None):
        calls.append({'directory': directory, 'regenerate': regenerate,
                      'size': size, 'local': local})
        cache, _e = tm.make_cache(tmp)
        return media.generate_media(m, tm.small_layout(), cache,
                                    directory=directory,
                                    regenerate=regenerate)

    def build(m):
        dk2.generate_sdcard = fake_generate_sdcard
        board = dk2.construct(
            m, svd=dk2.load_svd(local=source or None),
            sdcard={'generate': {'directory': str(Path(tmp, 'media')),
                                 'regenerate': True},
                    'snapshot': True})
        held['board'] = board
        card = board.sdcard
        out['image'] = [card.image.regenerated, str(card.image.path) ==
                        card.path, card.image.layout.name]
        out['drive'] = [card.drive.format, card.drive.snapshot,
                        card.drive is m.drives[dk2.SDCARD_DRIVE]]
        r = card.load(f['card.bin'], format='raw', partition='empty')
        out['low'] = r.low

    with Machine.local('arm', build, cpus=2) as m:
        board = held.pop('board')
        tm.dk2_kclk_on(m.memory)
        host = tm.SdHost(m.memory, tm.SDMMC1)
        out['sd_read'] = host.read(out['low'] // 512) == CARD_BLOB[:512]
        out['calls'] = calls
        out['card_path'] = board.sdcard.path
    return out


def test_generate_sdcard_branch():
    """construct(sdcard={'generate': ...}) with a synthetic generator."""
    with tempfile.TemporaryDirectory(prefix='u446-') as tmp:
        out = run_scenario('generate', tmp, _svd_arg())
        # a fresh run: the load went to the overlay, not the image
        got = run_scenario('read_card', out['card_path'], out['low'], 512)
    assert got['data'] != CARD_BLOB[:512].hex(), 'snapshot leaked'
    assert out['calls'] == [{'directory': str(Path(tmp, 'media')),
                             'regenerate': True, 'size': None,
                             'local': None}], out['calls']
    assert out['image'] == [True, True, 'card'], out
    assert out['drive'] == ['qcow2', True, True], out
    assert out['low'] == 0x600000 and out['sd_read'], out


test_generate_sdcard_branch.machine = True
test_generate_sdcard_branch.skip = _skip_svd


def scenario_make_card(m, tmp):
    return tm.scenario_make_card(m, tmp)


def test_spawn_build_firmware():
    """build(firmware=..., sdcard=...) through Machine.spawn build_args."""
    # pylint: disable=import-outside-toplevel
    import pyqemu.board as board
    target = MODULE.split('_qemu_', 1)[-1]
    with tempfile.TemporaryDirectory(prefix='u446-') as tmp:
        f = write_inputs(tmp)
        path = run_scenario('make_card', tmp)['path']
        loads = [{'target': 'system', 'path': f['retram.bin'],
                  'format': 'raw', 'address': RETRAM},
                 {'target': 'sdcard', 'path': f['card.bin'],
                  'format': 'raw', 'partition': 'fsbl1'}]
        with board.Machine.spawn(
                target, 'pyqemu.machines.stm32mp157c_dk2:build', cpus=2,
                pythonpath=[PKGDIR, SRCROOT, TESTS],
                build_args={'sdcard': {'path': path, 'format': 'qcow2'},
                            'firmware': loads}) as p:
            xp = p.qmp('human-monitor-command', **{
                'command-line': f'xp /4wx {RETRAM:#x}'})
        assert p.exitcode == 0, p.output
        assert not any(r in (p.output or '') for r in SANITIZER_REPORTS), \
            p.output
        words = [int(x, 16) for x in
                 re.findall(r'0x([0-9a-fA-F]{8})\b', xp.split(':', 1)[-1])]
        want = [int.from_bytes(RETRAM_BLOB[i:i + 4], 'little')
                for i in range(0, 16, 4)]
        assert words == want, xp
        # the load persisted in the card image (not a snapshot)
        with open(path, 'rb') as fh:
            assert fh.read(4) == b'QFI\xfb'
        got = run_scenario('read_card', path, 0x4400, len(CARD_BLOB))
        assert got['data'] == CARD_BLOB.hex(), got


test_spawn_build_firmware.machine = True
test_spawn_build_firmware.skip = _skip_svd


def scenario_read_card(m, path, offset, size):
    with m.open_image(path, read_only=True) as img:
        return {'data': img.read(int(offset), int(size)).hex()}


# --- harness ---------------------------------------------------------------

def child_main(argv):
    """Run scenario ``argv[0]`` here and print its JSON result: with
    ``argv[1] == 'local'`` inside a small ready machine, else alone."""
    # pylint: disable=import-outside-toplevel
    from pyqemu.board import Machine
    name, mode, args = argv[0], argv[1], argv[2:]
    fn = globals()[f'scenario_{name}']
    if mode == 'local':
        def build(m):
            m.add_cpu('cortex-a15-arm-cpu')
            m.add_ram('ram', 0, 0x10000)

        with Machine.local('arm', build) as m:
            out = fn(m, *args)
    else:
        out = fn(*args)
    print(json.dumps(out))


def run_scenario(name, *args, timeout=600):
    local = name in ('make_card', 'read_card')
    env = dict(os.environ)
    env['PYTHONPATH'] = os.pathsep.join([PKGDIR, SRCROOT, TESTS])
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    script = ('import sys, test_board_firmware; '
              'test_board_firmware.child_main(sys.argv[1:])')
    proc = subprocess.run([sys.executable, '-c', script, name,
                           'local' if local else 'own', *map(str, args)],
                          env=env, cwd=PKGDIR, check=False, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=timeout)
    assert proc.returncode == 0, (
        f'child exited with {proc.returncode}:\n{proc.stderr}')
    assert not any(r in proc.stderr for r in SANITIZER_REPORTS), (
        f'a sanitizer reported an error:\n{proc.stderr}')
    return json.loads(proc.stdout.splitlines()[-1])


def _skip_machine():
    if not PKGDIR:
        return 'PYQEMU_PKGDIR (the <build>/pyqemu directory) is not set'
    if MODULE.split('_qemu_', 1)[-1] != 'arm':
        return 'the scenario uses the arm target'
    return None


def main():
    global PKGDIR, MODULE  # pylint: disable=global-statement
    parser = argparse.ArgumentParser()
    parser.add_argument('--pkgdir', default=PKGDIR)
    parser.add_argument('--module', default=MODULE)
    parser.add_argument('-k', dest='only', default=None)
    args = parser.parse_args()
    PKGDIR, MODULE = args.pkgdir, args.module
    tm.PKGDIR, tm.MODULE = PKGDIR, MODULE
    failed = ran = 0
    for name, fn in sorted(globals().items()):
        if not name.startswith('test_') or not callable(fn):
            continue
        if args.only and args.only not in name:
            continue
        machine = getattr(fn, 'machine', False)
        if PKGDIR and not machine:
            # explicit: the pure tests are the pyqemu-board-firmware
            # test's; the <target> test runs the machine ones only
            print(f'SKIP {name}: pure Python, run without --pkgdir')
            continue
        reason = _skip_machine() if machine else None
        if reason is None and getattr(fn, 'skip', None) is not None:
            reason = fn.skip()
        if reason:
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
