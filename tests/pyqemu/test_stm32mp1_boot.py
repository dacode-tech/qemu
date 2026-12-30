#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# STM32MP1 mask-ROM handoff and CPU1 wake (E11 W4, U374; D74 2(a'),
# G2).  Pure Python: the STM32 v1 image header parser and checksum, the
# BootAPIContext public/contract layout split, the stub entry patch,
# the stub blob's A32 instruction shapes and handoff_boot's range,
# overlap, view and fallback checks; and, with a build tree, a DK2
# machine over the synthetic SVD whose rewritten stub at address 0
# boots a synthetic STM32 v1 image on CPU0, handles SGI 0 and
# wrong-magic SGI 8 without branching, wakes CPU1 on the right magic,
# checks a second SGI only after the first EOI, and powers off through
# PSCI.
#
# Run, with the build tree's pyvenv (on an ASan/UBSan build, with the
# environment of tests/pyqemu/meson.build):
#
#   <build>/pyvenv/bin/python3 tests/pyqemu/test_stm32mp1_boot.py \
#       --pkgdir <build>/pyqemu --stub <build>/pyqemu/machines/\
# stm32mp1_rom_stub.bin [--module qemu._qemu_arm]
#
# Without --pkgdir or --stub the machine scenario is skipped; the pure
# Python checks always run.

import argparse
import json
import os
import struct
import subprocess
import sys
import tempfile
import traceback

PKGDIR = os.environ.get('PYQEMU_PKGDIR')
MODULE = os.environ.get('PYQEMU_MODULE', 'qemu._qemu_arm')
STUB = os.environ.get('PYQEMU_STM32MP1_ROM_STUB')
TESTS = os.path.dirname(os.path.abspath(__file__))
SRCROOT = os.path.dirname(os.path.dirname(TESTS))
WHEEL = os.path.join(SRCROOT, 'python', 'wheels',
                     'qemu_qmp-0.0.6-py3-none-any.whl')
for p in (WHEEL, os.path.join(SRCROOT, 'python'), SRCROOT, TESTS):
    if p not in sys.path:
        sys.path.insert(0, p)
sys.dont_write_bytecode = True

# pylint: disable=wrong-import-position
from pyqemu.machines import stm32mp1_boot as boot  # noqa: E402

SANITIZER_REPORTS = ('ERROR: AddressSanitizer', 'ERROR: LeakSanitizer',
                     'runtime error:')
PAYLOAD_LOAD = 0x2FFC2500


class Skip(Exception):
    """A test precondition is not met."""


def make_image(payload, *, load_address=PAYLOAD_LOAD, entry=None,
               header_version=boot.STM32_IMAGE_VERSION_V1,
               magic=boot.STM32_IMAGE_MAGIC, length=None,
               checksum=None, binary_type=0x10):
    """Build an STM32 v1 image (header + payload) for the tests."""
    if entry is None:
        entry = load_address
    if length is None:
        length = len(payload)
    if checksum is None:
        checksum = sum(payload) & 0xffffffff
    header = bytearray(boot.STM32_IMAGE_HEADER_SIZE)
    struct.pack_into('<I', header, 0, magic)
    struct.pack_into('<I', header, 68, checksum)
    struct.pack_into('<I', header, 72, header_version)
    struct.pack_into('<I', header, 76, length)
    struct.pack_into('<I', header, 80, entry)
    struct.pack_into('<I', header, 88, load_address)
    struct.pack_into('<I', header, 96, 1)
    struct.pack_into('<I', header, 100, 1)
    struct.pack_into('<I', header, 104, 1)
    header[255] = binary_type
    return bytes(header) + bytes(payload)


def test_stm32_header_v1():
    """Parse a valid STM32 v1 header and refuse malformed images."""
    payload = bytes(range(1, 65))
    data = make_image(payload, entry=0x2FFC2600)
    img = boot.stm32_image_v1(data)
    assert img.magic == boot.STM32_IMAGE_MAGIC, img
    assert img.header_version == boot.STM32_IMAGE_VERSION_V1, img
    assert img.image_length == len(payload), img
    assert img.load_address == 0x2FFC2500, img
    assert img.image_entry_point == 0x2FFC2600, img
    assert img.payload == payload, img
    assert img.header == data[:256], img
    assert img.image == data, img
    assert img.load_base == 0x2FFC2400, img
    assert img.payload_checksum == sum(payload) & 0xffffffff, img
    assert img.binary_type == 0x10 and img.option_flags == 1, img
    # A file shorter than the header, a bad magic, a v2/major-2 header,
    # an unknown version, an incomplete payload and a tiny load address
    # are errors.
    payload = b'ABCD'
    bad = (
        (b'\x00' * 255, ValueError, None),
        (make_image(payload, magic=0x12345678), ValueError, 'magic'),
        (make_image(payload, header_version=0x00020000), ValueError, 'v2'),
        (make_image(payload, header_version=0x00030000), ValueError,
         'version'),
        (make_image(payload, length=len(payload) + 1), ValueError,
         'payload'),
        (make_image(payload, checksum=sum(payload) + 1), ValueError,
         'checksum'),
        (make_image(payload, load_address=0x80), ValueError, 'load'),
    )
    for data, exc, text in bad:
        try:
            boot.stm32_image_v1(data)
        except exc as e:
            if text is not None:
                assert text in str(e), (text, e)
        else:
            raise AssertionError(f'{exc.__name__} not raised')
    try:
        boot.stm32_image_v1('abc')
    except TypeError:
        pass
    else:
        raise AssertionError('a str image accepted')


def test_boot_api_context():
    """
    Packed BootAPIContext: the public TF-A STM32MP15 fields (148-byte
    struct) plus the D74/G2 private-model boot_action/stby/cstby fields
    and 12 trailing bytes (160-byte handoff contract).
    """
    ctx = boot.boot_api_context()
    # D74/G2 contract size: 12 bytes past the public 148-byte TF-A
    # STM32MP15 struct; the pinned BL2 reads nothing past 0x93 (D87 D4).
    assert len(ctx) == boot.BOOT_API_CONTEXT_SIZE == 160, len(ctx)
    # Public TF-A STM32MP15 fields.
    assert struct.unpack_from('<HH', ctx, 0) == (2, 2), ctx
    assert struct.unpack_from('<I', ctx, 88)[0] == \
        boot.BOOT_API_CTX_AUTH_NO == 0x7CFDD351, ctx
    assert struct.unpack_from('<I', ctx, 140)[0] == 24_000_000, ctx
    assert struct.unpack_from('<I', ctx, 144)[0] == 1, ctx
    # D74/G2 private-model fields in the public reserved area.
    assert struct.unpack_from('<I', ctx, 76)[0] == \
        boot.BOOT_API_CTX_BOOT_ACTION_COLD_BOOT_PROCESS == 0x09, ctx
    assert struct.unpack_from('<II', ctx, 80) == (0, 0), ctx
    assert ctx[4:76] == bytes(72), ctx
    assert ctx[92:140] == bytes(48), ctx
    assert ctx[148:] == bytes(12), ctx
    custom = boot.boot_api_context(boot_action=0x0C, auth_status=2,
                                   boot_interface_selected=1,
                                   boot_interface_instance=1,
                                   hse_clock_value_in_hz=25_000_000,
                                   boot_partition_used_toboot=2)
    assert struct.unpack_from('<HH', custom, 0) == (1, 1), custom
    assert struct.unpack_from('<I', custom, 76)[0] == 0x0C, custom
    assert struct.unpack_from('<I', custom, 88)[0] == 2, custom
    assert struct.unpack_from('<I', custom, 140)[0] == 25_000_000
    assert struct.unpack_from('<I', custom, 144)[0] == 2, custom
    for bad in (dict(boot_action=True), dict(auth_status=-1),
                dict(auth_status=1 << 32),
                dict(boot_interface_instance=1 << 16),
                dict(hse_clock_value_in_hz='x')):
        try:
            boot.boot_api_context(**bad)
        except (TypeError, ValueError):
            continue
        raise AssertionError(f'context {bad!r} accepted')


def _mov_imm16(word):
    """('movw'|'movt', imm16) for an A32 MOVW/MOVT immediate, else None."""
    op = word & 0x0ff00000
    if op == 0x03000000:
        return ('movw', (((word >> 16) & 0xf) << 12) | (word & 0xfff))
    if op == 0x03400000:
        return ('movt', (((word >> 16) & 0xf) << 12) | (word & 0xfff))
    return None


def test_stub_blob():
    """The emitted stub assembles to the expected A32 instruction shapes."""
    if not STUB or not os.path.isfile(STUB):
        return False
    with open(STUB, 'rb') as fh:
        blob = fh.read()
    assert len(blob) >= boot.STUB_ENTRY_SLOT_OFFSET + 4, len(blob)
    assert len(blob) % 4 == 0, len(blob)
    words = struct.unpack('<%dI' % (len(blob) // 4), blob)
    # ARMv7-A vectors: reset at 0 and IRQ at 0x18 are branches.
    for idx in (0, 6):
        assert (words[idx] & 0x0f000000) == 0x0a000000, hex(words[idx])
        assert (words[idx] & 0x00ffffff) != 0x00fffffe, hex(words[idx])
    # The unpatched CPU0 entry slot.
    assert struct.unpack_from('<I', blob, boot.STUB_ENTRY_SLOT_OFFSET)[0] \
        == boot.STUB_ENTRY_SENTINEL
    # The magic check uses MOVW/MOVT for 0xCA7FACE1 (low 0xACE1, high
    # 0xCA7F), independent of registers or exact instruction offsets.
    moves = {item for item in map(_mov_imm16, words) if item is not None}
    assert ('movw', 0xACE1) in moves, sorted(moves)
    assert ('movt', 0xCA7F) in moves, sorted(moves)
    # GIC and TAMP accesses: IAR/EOIR, SGI 0/8 enable, BKP4/BKP5.
    ldr_offsets = {w & 0xfff for w in words
                   if (w & 0xfff00000) == 0xe5900000}
    str_offsets = {w & 0xfff for w in words
                   if (w & 0xfff00000) == 0xe5800000}
    assert {0x00c, 0x110, 0x114} <= ldr_offsets, sorted(ldr_offsets)
    assert {0x010, 0x100} <= str_offsets, sorted(str_offsets)
    assert ('movw', 0x101) in moves, sorted(moves)
    patched = boot.patch_rom_stub(blob, PAYLOAD_LOAD)
    assert len(patched) == len(blob), patched
    assert patched[:0x20] == blob[:0x20], patched
    assert patched[0x20:0x24] == struct.pack('<I', PAYLOAD_LOAD)
    assert patched[0x24:] == blob[0x24:], patched
    assert blob[0x20:0x24] == bytes(4)
    for bad, text in (((blob, 1 << 32), 'entry'), ((blob, 0), 'entry'),
                      ((blob[:0x20], 1), 'short'),
                      ((patched, PAYLOAD_LOAD), 'sentinel')):
        try:
            boot.patch_rom_stub(*bad)
        except ValueError as e:
            assert text in str(e), (text, e)
        else:
            raise AssertionError(f'patch {bad!r} accepted')
    try:
        boot.patch_rom_stub('x', PAYLOAD_LOAD)
    except TypeError:
        pass
    else:
        raise AssertionError('a str blob accepted')
    return True


test_stub_blob.needs_stub = True


def test_default_stub_path_env():
    """PYQEMU_STM32MP1_ROM_STUB overrides the default blob path."""
    old = os.environ.get(boot.STUB_BLOB_ENV)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'stub.bin')
            blob = bytes(boot.STUB_ENTRY_SLOT_OFFSET + 8)
            with open(path, 'wb') as fh:
                fh.write(blob)
            os.environ[boot.STUB_BLOB_ENV] = path
            assert boot.default_stub_path() == path
            assert boot.load_stub_blob() == blob
    finally:
        if old is None:
            os.environ.pop(boot.STUB_BLOB_ENV, None)
        else:
            os.environ[boot.STUB_BLOB_ENV] = old


class _FakeMemory:
    def __init__(self):
        self.writes = []


class _FakeMachine:
    """Machine.load_data (U472): each ROM blob recorded on its target as
    (address, data, name)."""

    def __init__(self):
        self.memory = _FakeMemory()

    def load_data(self, target, data, *, address, name):
        target.writes.append((address, bytes(data), name))


class _FakeView:
    def __init__(self):
        self.writes = []


class _FakeConstruction:
    def __init__(self, views=None, regions=None):
        self.views = {} if views is None else views
        self.regions = {} if regions is None else regions


class _FakeRegion:
    def __init__(self, size):
        self.size = size


def _zero_stub(size=0xD4):
    return bytes(size)


def test_handoff_boot_views():
    """handoff_boot writes stub, image and context through the view."""
    payload = bytes(range(16))
    data = make_image(payload)
    view = _FakeView()
    machine = _FakeMachine()
    construction = _FakeConstruction(
        {'secure': view}, {'rom': _FakeRegion(boot.STM32MP1_ROM_SIZE)})
    parsed = boot.handoff_boot(machine, construction, data,
                               stub_blob=_zero_stub())
    assert parsed.payload == payload
    assert not machine.memory.writes
    assert [(addr, len(blob)) for addr, blob, _ in view.writes] == [
        (0, 0xD4), (0x2FFC2400, len(data)), (0x2FFC0000, 160)]
    # U472 (D89): reset-reloaded ROM blobs of the secure view
    assert [name for _, _, name in view.writes] == \
        list(boot.BOOT_BLOB_NAMES)
    assert struct.unpack_from('<I', view.writes[0][1], 0x20)[0] == \
        PAYLOAD_LOAD
    assert view.writes[1][1] == data
    assert view.writes[2][1] == boot.boot_api_context()


def test_handoff_boot_fallback():
    """Without views, handoff_boot falls back to system write_rom()."""
    data = make_image(b'RAM!')
    for construction in (_FakeConstruction({}, {}), None):
        machine = _FakeMachine()
        boot.handoff_boot(machine, construction, data,
                          stub_blob=_zero_stub())
        assert [(addr, len(blob))
                for addr, blob, _ in machine.memory.writes] == [
            (0, 0xD4), (0x2FFC2400, len(data)),
            (0x2FFC0000, 160)]


def test_soc_boot_handoff_context():
    """
    stm32mp157.boot_handoff passes context= through (D87 D2(a)); None
    is the SoC default (eMMC, instance 2).
    """
    # pylint: disable=import-outside-toplevel
    from pyqemu.machines import stm32mp157 as soc
    from pyqemu.machines import stm32mp157c_dk2 as dk2
    data = make_image(b'CTX!')
    for context, want in ((None, boot.boot_api_context()),
                          (dk2.BOOT_CONTEXT, dk2.BOOT_CONTEXT)):
        view = _FakeView()
        soc.boot_handoff(_FakeMachine(), _FakeConstruction(
            {'secure': view}), data, stub_blob=_zero_stub(),
            context=context)
        assert view.writes[2][0] == boot.BOOT_API_CONTEXT_ADDR
        assert view.writes[2][1] == want, view.writes[2][1].hex()
    view = _FakeView()
    try:
        soc.boot_handoff(_FakeMachine(), _FakeConstruction(
            {'secure': view}), data, stub_blob=_zero_stub(),
            context=bytes(148))
    except ValueError:
        pass
    else:
        raise AssertionError('a 148-byte context accepted')
    assert not view.writes


def test_dk2_boot_context():
    """
    The DK2 BootAPIContext (D87 D2(a)): SD (1) on SDMMC1 (instance 1),
    the SoC defaults otherwise; the offsets the pinned BL2 reads (D4).
    """
    # pylint: disable=import-outside-toplevel
    from pyqemu.machines import stm32mp157c_dk2 as dk2
    ctx = dk2.BOOT_CONTEXT
    assert 'BOOT_CONTEXT' in dk2.__all__ and 'ROM_TARGET' in dk2.__all__
    assert len(ctx) == 160
    assert struct.unpack_from('<HH', ctx, 0) == (1, 1), ctx.hex()
    assert boot.BOOT_API_CTX_BOOT_INTERFACE_SEL_FLASH_SD == 1
    assert struct.unpack_from('<I', ctx, 0x4C)[0] == 0x09
    assert struct.unpack_from('<I', ctx, 0x58)[0] == 0x7CFDD351
    assert struct.unpack_from('<I', ctx, 0x90)[0] == 1
    assert ctx[4:] == boot.boot_api_context()[4:]


def test_stm32mp15_mask_rom():
    """
    Stm32Mp15MaskRom behind a MaskRomTarget (D87 D6): the board context
    and the ranges/entry of the handoff, its refusals before any write.
    """
    # pylint: disable=import-outside-toplevel
    from pyqemu import firmware as fw
    from pyqemu.machines import stm32mp157 as soc
    from pyqemu.machines import stm32mp157c_dk2 as dk2
    payload = bytes(range(32))
    data = make_image(payload, entry=PAYLOAD_LOAD + 4)
    view = _FakeView()
    loader = soc.Stm32Mp15MaskRom(_FakeMachine(), _FakeConstruction(
        {'secure': view}), context=dk2.BOOT_CONTEXT,
        stub_blob=_zero_stub())
    assert loader.formats == ('stm32-v1',) == (soc.MASK_ROM_FORMAT,)
    assert loader.context == dk2.BOOT_CONTEXT
    t = fw.MaskRomTarget('rom', loader)
    with tempfile.TemporaryDirectory(prefix='u460-') as tmp:
        path = os.path.join(tmp, 'fsbl.stm32')
        with open(path, 'wb') as fh:
            fh.write(b'JUNK' + data + b'TAIL')
        r = t.load(path, format='stm32-v1', offset=4, size=len(data))
        assert r == fw.Loaded('rom', 'mask-rom', 'stm32-v1', path, 0,
                              0x2FFC2400 + len(data),
                              0xD4 + 160 + len(data),
                              PAYLOAD_LOAD + 4), r
        assert [(a, len(b)) for a, b, _ in view.writes] == [
            (0, 0xD4), (0x2FFC2400, len(data)), (0x2FFC0000, 160)]
        assert view.writes[2][1] == dk2.BOOT_CONTEXT
        assert struct.unpack_from('<I', view.writes[0][1], 0x20)[0] == \
            PAYLOAD_LOAD + 4
        # the whole file is not an STM32 image (leading junk): the
        # parser refuses it before any write
        view.writes.clear()
        try:
            t.load(path, format='stm32-v1')
        except ValueError as e:
            assert 'magic' in str(e), e
        else:
            raise AssertionError('a bad image accepted')
        assert not view.writes
    try:
        loader.handoff(data, format='raw', path='x')
    except ValueError:
        pass
    else:
        raise AssertionError('a raw handoff accepted')
    try:
        soc.Stm32Mp15MaskRom(None, None, context='x')
    except TypeError:
        pass
    else:
        raise AssertionError('a str context accepted')
    assert not view.writes


def test_handoff_boot_errors():
    """handoff_boot range, overlap, view and argument checks write nothing."""
    def raises(data, text, *, construction=None, stub=None, **kw):
        view = _FakeView()
        if construction is None:
            construction = _FakeConstruction(
                {'secure': view},
                {'rom': _FakeRegion(boot.STM32MP1_ROM_SIZE)})
        machine = _FakeMachine()
        views = list(getattr(construction, 'views', {}).values())
        try:
            boot.handoff_boot(machine, construction, data,
                              stub_blob=stub if stub is not None
                              else _zero_stub(), **kw)
        except ValueError as e:
            assert text in str(e), (text, e)
        else:
            raise AssertionError(f'handoff ({text!r}) accepted')
        assert not machine.memory.writes, machine.memory.writes
        assert all(not v.writes for v in views if hasattr(v, 'writes'))

    # 260-byte images over the 212-byte stub (reviewer example: header
    # at 0 for load 0x100; tail overlap for load 0x1d0).
    big = make_image(bytes(260), load_address=0x100)
    raises(big, 'stub')
    raises(make_image(bytes(260), load_address=0x1d0), 'stub')
    # Context overlap, 32-bit wrap, tiny ROM, bad entry, bad context,
    # short stub and bad ROM size.
    raises(make_image(b'ABCD', load_address=0x2FFC0100), 'BootAPIContext')
    raises(make_image(bytes(0x300), load_address=0xFFFFFF00), 'wraps')
    raises(make_image(b'ABCD'), 'ROM size', rom_size=0xC0)
    raises(make_image(b'ABCD', entry=0), 'entry point')
    raises(make_image(b'ABCD', entry=0x20000000), 'entry point')
    raises(make_image(b'ABCD'), 'BootAPIContext', context=b'x' * 159)
    raises(make_image(b'ABCD'), 'short', stub=b'\x00' * 0x20)
    raises(make_image(b'ABCD'), 'ROM size', rom_size=0)
    # Views exist but the requested view is missing: no silent fallback.
    view = _FakeView()
    construction = _FakeConstruction({'secure': view})
    raises(make_image(b'ABCD'), 'view', construction=construction,
           view_id='typo')
    # A stub over the ROM bound and a malformed stub type.
    raises(make_image(b'ABCD'), 'ROM size',
           stub=_zero_stub(0x20001))
    try:
        boot.handoff_boot(_FakeMachine(), None, make_image(b'ABCD'),
                          stub_blob='x')
    except TypeError:
        pass
    else:
        raise AssertionError('a str stub accepted')


# The machine: CPU1 wake through the stub and GICC ack/EOI

CHILD = r'''
import dataclasses, json, os, struct, sys
from pyqemu.board import Machine
from pyqemu.construct import construct_from_ir, prepare
from pyqemu.machines import stm32mp157c_dk2 as dk2
from pyqemu.machines import stm32mp1_boot as boot
import stm32mp157_synth as synth

target, stub_path = sys.argv[1], sys.argv[2]
PSCI_CONDUIT_SMC = 1
PAYLOAD_LOAD = 0x2FFC2500
HEADER_LOAD = PAYLOAD_LOAD - boot.STM32_IMAGE_HEADER_SIZE
RESULT = 0x2FFE0000
GICD_BASE = 0xA0021000
TAMP_BASE = 0x5C00A000
SECONDARY_OFFSET = 0x200
SECONDARY_ADDR = PAYLOAD_LOAD + SECONDARY_OFFSET
TRAP_OFFSET = 0x300
TRAP_ADDR = PAYLOAD_LOAD + TRAP_OFFSET


def movw(rd, imm):
    imm &= 0xffff
    return 0xe3000000 | ((imm >> 12) << 16) | (rd << 12) | (imm & 0xfff)


def movt(rd, imm):
    return movw(rd, imm) | 0x00400000


def mov_reg(rd, rm):
    return 0xe1a00000 | (rd << 12) | rm


def ldr(rt, rn, off=0):
    return 0xe5900000 | (rn << 16) | (rt << 12) | off


def strw(rt, rn, off=0):
    return 0xe5800000 | (rn << 16) | (rt << 12) | off


def cmp_imm(rn, imm):
    return 0xe3500000 | (rn << 16) | (imm & 0xff)


def subs_imm(rd, rn, imm):
    return 0xe2500000 | (rn << 16) | (rd << 12) | (imm & 0xff)


def add_imm(rd, rn, imm):
    return 0xe2800000 | (rn << 16) | (rd << 12) | (imm & 0xff)


class Code:
    def __init__(self):
        self.words, self.labels, self.fixups = [], {}, []

    def emit(self, word):
        self.words.append(word & 0xffffffff)

    def mov32(self, rd, value):
        self.emit(movw(rd, value))
        self.emit(movt(rd, value >> 16))

    def label(self, name):
        self.labels[name] = len(self.words)

    def branch(self, cond, name):
        self.fixups.append((len(self.words), (cond << 28) | 0x0a000000,
                            name))
        self.emit(0)

    def bytes(self):
        for idx, base, name in self.fixups:
            imm = (self.labels[name] - (idx + 2)) & 0xffffff
            self.words[idx] = base | imm
        return b''.join(w.to_bytes(4, 'little') for w in self.words)


def payload():
    c = Code()
    c.emit(mov_reg(4, 0))            # save the boot context pointer r0
    c.mov32(5, RESULT)
    c.emit(strw(4, 5, 0))
    c.mov32(6, TAMP_BASE)
    c.mov32(8, GICD_BASE)
    # Phase 1: BKP5 points at the trap entry and BKP4 holds a wrong
    # magic; a handler that branches without checking the magic lands in
    # the trap entry, which sets RESULT+12.
    c.mov32(7, TRAP_ADDR)
    c.emit(strw(7, 6, 0x114))        # TAMP_BKP5R = trap entry
    c.mov32(7, 0xCA7FACE0)           # wrong core 1 magic
    c.emit(strw(7, 6, 0x110))        # TAMP_BKP4R
    # Early secondary-release SGI 0 preamble: EOI, no branch.
    c.mov32(9, (1 << 17) | 0)        # target CPU1, SGI 0
    c.emit(strw(9, 8, 0xf00))        # GICD_SGIR
    # Burst of SGI 8 with the wrong magic: every one must EOI and return
    # to WFI instead of branching to BKP5.
    c.mov32(9, (1 << 17) | 8)        # target CPU1, SGI 8
    c.mov32(10, 0x100)
    c.label('wrong_outer')
    c.mov32(11, 0x100)
    c.emit(strw(9, 8, 0xf00))        # GICD_SGIR
    c.label('wrong_inner')
    c.emit(subs_imm(11, 11, 1))
    c.branch(0x1, 'wrong_inner')     # bne wrong_inner
    c.emit(subs_imm(10, 10, 1))
    c.branch(0x1, 'wrong_outer')     # bne wrong_outer
    # Phase 2: valid BKP5/BKP4 magic, then SGI 8 until CPU1 wakes twice
    # (the second wake is only possible after the first EOI).
    c.mov32(7, SECONDARY_ADDR)
    c.emit(strw(7, 6, 0x114))        # TAMP_BKP5R = secondary entry
    c.mov32(7, 0xCA7FACE1)
    c.emit(strw(7, 6, 0x110))        # TAMP_BKP4R = core 1 magic
    c.mov32(10, 0x20000)             # bounded wait
    c.label('send')
    c.emit(strw(9, 8, 0xf00))        # GICD_SGIR
    c.emit(ldr(7, 5, 4))             # CPU1 wake counter
    c.emit(cmp_imm(7, 2))
    c.branch(0xa, 'success')         # bge success
    c.emit(subs_imm(10, 10, 1))
    c.branch(0x1, 'send')            # bne send
    c.mov32(4, 0xbad)
    c.emit(strw(4, 5, 8))
    c.branch(0xe, 'poweroff')
    c.label('success')
    c.mov32(4, 0x600d)
    c.emit(strw(4, 5, 8))
    c.label('poweroff')
    c.mov32(0, 0x84000008)           # PSCI SYSTEM_OFF over SMC
    c.emit(0xe1600070)               # smc #0
    c.label('halt')
    c.branch(0xe, 'halt')
    room = SECONDARY_OFFSET - len(c.words) * 4
    assert room >= 0, len(c.words) * 4
    code = c.bytes() + bytes(room)
    # The secondary entry avoids the stub's handler registers (r1, r4,
    # r6) so the second SGI can re-enter the handler for the EOI check.
    s = Code()
    s.mov32(5, RESULT)
    s.emit(ldr(7, 5, 4))
    s.emit(add_imm(7, 7, 1))
    s.emit(strw(7, 5, 4))
    s.emit(0xf57ff05f)               # dmb sy
    s.emit(0xf1080080)               # cpsie i
    s.label('wait')
    s.emit(0xe320f003)               # wfi
    s.branch(0xe, 'wait')            # b wait
    code += s.bytes()
    assert len(code) <= TRAP_OFFSET, len(code)
    code += bytes(TRAP_OFFSET - len(code))
    # Trap entry: a wrong-magic branch sets RESULT+12.
    t = Code()
    t.mov32(5, RESULT)
    t.mov32(7, 0xBAD00001)
    t.emit(strw(7, 5, 12))
    t.label('trap')
    t.branch(0xe, 'trap')            # b trap
    return code + t.bytes()


def make_image(data):
    header = bytearray(256)
    struct.pack_into('<I', header, 0, boot.STM32_IMAGE_MAGIC)
    struct.pack_into('<I', header, 68, sum(data) & 0xffffffff)
    struct.pack_into('<I', header, 72, boot.STM32_IMAGE_VERSION_V1)
    struct.pack_into('<I', header, 76, len(data))
    struct.pack_into('<I', header, 80, PAYLOAD_LOAD)
    struct.pack_into('<I', header, 88, PAYLOAD_LOAD)
    struct.pack_into('<I', header, 96, 1)
    struct.pack_into('<I', header, 100, 1)
    struct.pack_into('<I', header, 104, 1)
    header[255] = 0x10
    return bytes(header) + data


with open(stub_path, 'rb') as fh:
    raw_stub = fh.read()
old_env = os.environ.pop(boot.STUB_BLOB_ENV, None)
try:
    default_stub = boot.default_stub_path()
    default_stub_ok = os.path.samefile(default_stub, stub_path)
    default_blob_ok = boot.load_stub_blob() == raw_stub
finally:
    if old_env is not None:
        os.environ[boot.STUB_BLOB_ENV] = old_env

ir = dk2.machine_ir(synth.svd(), strict_gates=False)
devs = tuple(
    dataclasses.replace(d, props={**d.props, 'psci-conduit':
                                  PSCI_CONDUIT_SMC})
    if d.role == 'cpu' else d for d in ir.devices)
plan = prepare(dataclasses.replace(ir, devices=devs))
image = make_image(payload())
held = {}


class Builder:
    def local_options(self):
        opts = {'cpus': plan.cpus}
        if plan.machine_props:
            opts['props'] = plan.machine_props
        return opts

    def __call__(self, m):
        c = construct_from_ir(m, plan, warn=None)
        held['c'] = c
        dk2.boot_handoff(m, c, image, stub_path=stub_path)
        held['img'] = image


b = Builder()
out = {'default_stub_ok': default_stub_ok,
       'default_blob_ok': default_blob_ok, 'stub_len': len(raw_stub)}
with Machine.local(target, b, **b.local_options()) as m:
    out['run'] = m.run()
    out['result'] = list(struct.unpack(
        '<IIII', m.memory.read(RESULT, 16)))
    out['ctx'] = m.memory.read(boot.BOOT_API_CONTEXT_ADDR,
                               boot.BOOT_API_CONTEXT_SIZE).hex()
    out['hdr_magic'] = int.from_bytes(
        m.memory.read(HEADER_LOAD, 4), 'little')
    out['payload_word0'] = int.from_bytes(
        m.memory.read(PAYLOAD_LOAD, 4), 'little')
    view = held['c'].views['secure']
    expected = boot.patch_rom_stub(raw_stub, PAYLOAD_LOAD)
    out['stub_ok'] = view.read(0, len(expected)) == expected
print(json.dumps(out))
'''


def _skip_machine():
    if not PKGDIR:
        return 'PYQEMU_PKGDIR (the <build>/pyqemu directory) is not set'
    if MODULE.split('_qemu_', 1)[-1] != 'arm':
        return 'the scenario uses the arm target'
    if not STUB or not os.path.isfile(STUB):
        return 'no --stub / PYQEMU_STM32MP1_ROM_STUB blob'
    return None


def test_cpu1_boot_handoff():
    """
    The DK2 stub boots CPU0, handles SGI 0 and wrong-magic SGI 8, wakes
    CPU1 on the right magic and delivers a second SGI only after EOI.
    """
    reason = _skip_machine()
    if reason:
        raise Skip(reason)
    env = dict(os.environ)
    env['PYTHONPATH'] = os.pathsep.join([PKGDIR, SRCROOT, TESTS])
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    proc = subprocess.run([sys.executable, '-c', CHILD, 'arm', STUB],
                          env=env, cwd=PKGDIR, check=False, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=180)
    assert proc.returncode == 0, proc.stderr
    assert not any(r in proc.stderr for r in SANITIZER_REPORTS), proc.stderr
    out = json.loads(proc.stdout.splitlines()[-1])
    assert out['run'] == 0, out
    r0, counter, status, wrong_flag = out['result']
    assert r0 == boot.BOOT_API_CONTEXT_ADDR, hex(r0)
    # A branch on the wrong magic would have set the trap flag.
    assert wrong_flag == 0, hex(wrong_flag)
    # The first valid-magic SGI wakes CPU1; the second one can only be
    # delivered after the first GICC_EOIR cleared the active SGI.
    assert counter >= 2, out['result']
    assert status == 0x600d, hex(status)
    assert out['ctx'] == boot.boot_api_context().hex(), out['ctx']
    assert out['hdr_magic'] == boot.STM32_IMAGE_MAGIC, out
    assert out['payload_word0'] == 0xe1a04000, hex(out['payload_word0'])
    assert out['stub_ok'] is True, out
    assert out['default_stub_ok'] is True, out
    assert out['default_blob_ok'] is True, out
    assert out['stub_len'] >= 0x24 and out['stub_len'] % 4 == 0, out


test_cpu1_boot_handoff.machine = True


# U472 (D89 2A): a guest reset (RCC_MP_GRSTCSETR.MPSYSRST) on the
# pinned-SVD DK2 reloads the mask-ROM handoff: the FSBL stand-in below
# dirties its own data word and the BootAPIContext, requests the reset,
# and after it (RCC_MP_RSTSSETR.MPSYSRSTF set) finds both fresh.
RELOAD_CHILD = r"""
import json, os, signal, struct, sys, tempfile, threading, time
from pyqemu.board import Machine
from pyqemu.peripheral import Attrs
from pyqemu.machines import stm32mp157c_dk2 as dk2
from pyqemu.machines import stm32mp1_boot as boot

LOAD = 0x2FFC2500
DATA = LOAD + 0x100
RESULT = 0x2FFF0000


def movw(rd, imm):
    return 0xe3000000 | (imm >> 12) << 16 | rd << 12 | imm & 0xfff


def movt(rd, imm):
    return 0xe3400000 | (imm >> 12) << 16 | rd << 12 | imm & 0xfff


def mov32(rd, v):
    return [movw(rd, v & 0xffff), movt(rd, v >> 16)]


def ldr(rt, rn, off=0):
    return 0xe5900000 | rn << 16 | rt << 12 | off


def strw(rt, rn, off=0):
    return 0xe5800000 | rn << 16 | rt << 12 | off


code = (mov32(4, 0x5000_0420) +            # r4 = RCC_MP_RSTSSETR
        [ldr(5, 4)] +                      # r5 = reset flags
        mov32(6, RESULT) +
        [ldr(7, 6), 0xe2877001, strw(7, 6),    # ++boot count
         0xe086a207] +                     # r10 = RESULT + 16 * count
        mov32(8, DATA) +
        [ldr(9, 8), ldr(12, 0),            # own data word, context[0]
         strw(5, 10), strw(9, 10, 4), strw(12, 10, 8),
         0xe3150040])                      # tst r5, #MPSYSRSTF
tail = (mov32(11, 0xdead) + [strw(11, 8),  # dirty the image
        0xe3a0b000, strw(11, 0)] +         # and the context
        mov32(4, 0x5000_0404) +            # RCC_MP_GRSTCSETR
        [0xe3a0b001, strw(11, 4), 0xeafffffe])
code += [0x1a000000 | len(tail) - 1] + tail      # bne done
code += [0xe320f003, 0xeafffffd]                 # done: wfi; b .-4
payload = b''.join(w.to_bytes(4, 'little') for w in code)
payload += bytes(0x100 - len(payload)) + (0x11111111).to_bytes(4, 'little')
header = bytearray(256)
struct.pack_into('<I', header, 0, boot.STM32_IMAGE_MAGIC)
struct.pack_into('<I', header, 68, sum(payload) & 0xffffffff)
struct.pack_into('<I', header, 72, boot.STM32_IMAGE_VERSION_V1)
struct.pack_into('<I', header, 76, len(payload))
struct.pack_into('<I', header, 80, LOAD)
struct.pack_into('<I', header, 88, LOAD)
struct.pack_into('<IIII', header, 96, 1, 1, 1, 0)
header[255] = 0x10
tmp = tempfile.mkdtemp(prefix='u472-')
path = os.path.join(tmp, 'fsbl.stm32')
with open(path, 'wb') as fh:
    fh.write(bytes(header) + payload)
held = {}


def build(m):
    held['b'] = dk2.construct(m, firmware=[
        {'target': 'rom', 'path': path, 'format': 'stm32-v1'}])
    held['loaded'] = True


out = {}
with Machine.local(sys.argv[1], build, cpus=2) as m:
    threading.Thread(target=lambda: (time.sleep(3.0), os.kill(
        os.getpid(), signal.SIGTERM)), daemon=True).start()
    out['run'] = m.run()
    view = held['b'].construction.views['secure']
    sec = Attrs(secure=True)
    words = struct.unpack('<13I', view.read(RESULT, 52, sec))
    out['count'] = words[0]
    out['boots'] = [list(words[4 + 4 * i:7 + 4 * i]) for i in range(2)]
    out['data'] = struct.unpack('<I', view.read(DATA, 4, sec))[0]
    out['ctx'] = view.read(boot.BOOT_API_CONTEXT_ADDR, 4, sec).hex()
print(json.dumps(out))
"""


def test_guest_reset_reload():
    """
    U472 (D89 2A): the DK2's mask-ROM handoff is reloaded at a guest
    reset: the FSBL stand-in's second boot (MPSYSRSTF set) sees its own
    data word and the BootAPIContext fresh, not what its first boot
    wrote before it requested the reset through RCC_MP_GRSTCSETR.
    """
    reason = _skip_machine()
    if reason:
        raise Skip(reason)
    # pylint: disable=import-outside-toplevel
    from pyqemu import catalogue as cat
    from pyqemu.ir import ProvenanceError
    from pyqemu.machines import stm32mp157c_dk2 as dk2
    try:
        dk2.load_svd(cat.InputCache.user(allow_fetch=False))
    except ProvenanceError as e:
        raise Skip(f'the pinned STM32MP157 SVD is not available ({e})') \
            from e
    env = dict(os.environ)
    env['PYTHONPATH'] = os.pathsep.join([PKGDIR, SRCROOT, TESTS])
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    env[boot.STUB_BLOB_ENV] = STUB
    proc = subprocess.run([sys.executable, '-c', RELOAD_CHILD, 'arm'],
                          env=env, cwd=PKGDIR, check=False, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=180)
    assert proc.returncode == 0, proc.stderr
    assert not any(r in proc.stderr for r in SANITIZER_REPORTS), proc.stderr
    out = json.loads(proc.stdout.splitlines()[-1])
    assert out['run'] == 0, out
    ctx0 = int.from_bytes(dk2.BOOT_CONTEXT[:4], 'little')
    # two boots: the first without reset flag, the second after the
    # guest reset (MPSYSRSTF), both with the fresh data word and context
    assert out['count'] == 2, out
    assert out['boots'] == [[0, 0x11111111, ctx0],
                            [0x40, 0x11111111, ctx0]], out
    # the second boot did not dirty them again
    assert out['data'] == 0x11111111, out
    assert out['ctx'] == dk2.BOOT_CONTEXT[:4].hex(), out


def main():
    global PKGDIR, MODULE, STUB  # pylint: disable=global-statement
    parser = argparse.ArgumentParser()
    parser.add_argument('--pkgdir', default=PKGDIR)
    parser.add_argument('--module', default=MODULE)
    parser.add_argument('--stub', default=STUB)
    args = parser.parse_args()
    PKGDIR, MODULE, STUB = args.pkgdir, args.module, args.stub
    failed = ran = 0
    for name, fn in sorted(globals().items()):
        if not name.startswith('test_') or not callable(fn):
            continue
        try:
            result = fn()
            if result is False:
                print(f'SKIP {name}: stub blob is not available')
                continue
            ran += 1
            print(f'PASS {name}')
        except Skip as e:
            print(f'SKIP {name}: {e}')
        except Exception:  # pylint: disable=broad-except
            failed += 1
            print(f'FAIL {name}')
            traceback.print_exc()
    if failed:
        return 1
    return 0 if ran else 77


if __name__ == '__main__':
    sys.exit(main())
