# SPDX-License-Identifier: GPL-2.0-or-later
"""
pyqemu.machines.stm32mp1_boot: the STM32MP15 mask-ROM handoff (U374).

D74 2(a') and the 2026-12-24 G2 note: the machine handoff keeps the ST
mask-ROM contract while the ROM source is the rewritten A32 stub in
``pyqemu/machines/stm32mp1_rom_stub.S``.  This module is pure Python
(no extension and no QEMU import) and holds no module level mutable
state.

Provenance
----------

The STM32 image header v1 layout (magic 'S' 'T' 'M' 0x32, 256-byte
header, checksum, version, length, entry point, load address) is the
public ST format also used by TF-A's ``tools/stm32image/stm32image.c``
and U-Boot's ``tools/stm32image.c``.  The payload checksum is the
8-bit byte sum of the payload; the signature is not verified (D74 skips
the ROM signature check).

The following ``boot_api_context_t`` facts are from the BSD-3-Clause
current TF-A ``plat/st/stm32mp1/include/boot_api.h`` for STM32MP15:

- ``boot_interface_selected``/``boot_interface_instance`` at 0/2, the
  eMMC selector value 2, the SD selector value 1, the 24 MHz HSE
  value and the TAMP BKP4/BKP5 indices (4 and 5);
- public reserved words (``reserved[3]`` then ``reserved2[2]``) at
  offsets 68..87, ``auth_status`` at 88, ``hse_clock_value_in_hz`` at
  140 and ``boot_partition_used_toboot`` at 144, in a 148-byte packed
  struct.

The handoff context is the 160-byte layout used by the user's private
STM32MP1 models (D62): it places ``boot_action``,
``stby_exit_status`` and ``cstby_exit_status`` at 76/80/84 in the
public reserved area and has 12 extra trailing bytes after the public
148-byte struct (offset 0x2FFC0094..0x2FFC009F).  Those fields and the
160-byte size are the D74/G2 handoff contract, not current TF-A
STM32MP15 struct facts.  The cold-boot ``boot_action`` value 0x09 is
likewise part of that contract, not a current TF-A STM32MP15 constant.
The handoff timing and values follow the user's private models; no
private names or paths are reproduced here.

Pinned-image evidence (D87 D4, U459): the disassembly of the pinned
OpenSTLinux DK2 TF-A BL2 (``tf-a-stm32mp157c-dk2-optee-sdcard.stm32``,
TF-A v2.14.8-stm32mp1-r1.0) reads the context at four places only:
the boot interface selector and instance at 0/2, ``boot_action`` at
0x4C (76; only the standby-exit value 0x0B is acted on, so 0x09 is a
plain cold boot), ``auth_status`` at 0x58 (88; only logged) and the
boot partition at 0x90 (144).  Nothing past 0x93 is read, so the
160-byte layout is kept (the 12 trailing bytes are harmless).  BL2
panics unless the boot interface is 1 (SD); instance 1 selects SDMMC1
(0x58005000).  The SoC default here stays eMMC/instance 2 (D87 D2(a));
a board passes its own context (the DK2's ``BOOT_CONTEXT``: SD,
SDMMC1).

The ``auth_status`` value is pinned by D74/G2 to ``0x7CFDD351``
(user decision 2026-12-25) and kept for unsigned images by D87 D3:
the pinned FSBL is unsigned (``option_flags`` 1, zero signature) and
BL2 only logs the value ("Bootrom authentication succeeded" for any
value other than 0 or 1).  Signed images are assumed valid: the
handoff does not verify ROM signatures.  Current TF-A spells
``BOOT_API_CTX_AUTH_NO`` as ``0`` for STM32MP15 and uses
``0x7CFDD351`` for STM32MP13; the D74/G2 value is kept as a named
constant.

Handoff
-------

`stm32_image_v1` parses and validates an STM32 v1 image.  `handoff_boot`
then:

- checks the stub fits the ROM size (default `STM32MP1_ROM_SIZE` or the
  ``rom`` region size) and that the image does not overlap the stub,
  the BootAPIContext, or wrap the 32-bit address space;
- loads the generated stub blob at address 0, patching the word at
  `STUB_ENTRY_SLOT_OFFSET` (offset 0x20) with the image entry point;
- loads the image at ``load_address - STM32_IMAGE_HEADER_SIZE``: the
  256-byte header sits directly before the payload (the public ST/TF-A
  layout), so the payload starts at the header's ``load_address``;
- writes the packed BootAPIContext at `BOOT_API_CONTEXT_ADDR`
  (0x2FFC0000), matching the r0 value the stub puts in CPU0's r0.

All three are QEMU ROM blobs (`pyqemu.board.Machine.load_data`, D87
D5(b), D89; ``qemu:U472``) in the CPU's secure view, written at
machine-ready and again at every system reset: a guest reset (e.g. the
RCC ``MPSYSRST``) restarts from the fresh stub, FSBL and context, not
from what the firmware left in SYSRAM.  The handoff therefore runs
inside the construction hook only.

The stub blob is a build output (``stm32mp1_rom_stub.bin`` under
``<build>/pyqemu/machines``), found next to the installed extension or
overridden with ``PYQEMU_STM32MP1_ROM_STUB`` or an explicit path.
"""

import dataclasses
import importlib.util
import os
import struct

__all__ = (
    'STM32_IMAGE_HEADER_SIZE', 'STM32_IMAGE_MAGIC',
    'STM32_IMAGE_VERSION_V1', 'STM32MP1_ROM_SIZE',
    'ROM_STUB_ADDRESS', 'ROM_STUB_NAME',
    'STUB_ENTRY_SLOT_OFFSET', 'STUB_ENTRY_SENTINEL', 'STUB_BLOB_ENV',
    'BOOT_API_CONTEXT_ADDR', 'BOOT_API_CONTEXT_SIZE',
    'BOOT_API_CTX_BOOT_ACTION_COLD_BOOT_PROCESS',
    'BOOT_API_CTX_AUTH_NO', 'BOOT_API_CTX_BOOT_INTERFACE_SEL_FLASH_SD',
    'BOOT_API_CTX_BOOT_INTERFACE_SEL_FLASH_EMMC',
    'BOOT_API_CTX_HSE_CLOCK_VALUE_24_MHZ',
    'BOOT_API_CTX_BOOT_PARTITION_FSBL1',
    'Stm32Image', 'stm32_image_v1', 'read_stm32_v1_image',
    'boot_api_context', 'patch_rom_stub', 'default_stub_path',
    'load_stub_blob', 'handoff_boot', 'BOOT_BLOB_NAMES',
)

#: the ROM blob names of the handoff (stub, image, context; U472)
BOOT_BLOB_NAMES = ('stm32mp1-rom-stub', 'stm32mp1-fsbl',
                   'stm32mp1-boot-context')

# STM32 image header v1 (struct stm32_header_v1, 256 bytes).
STM32_IMAGE_HEADER_SIZE = 256
STM32_IMAGE_MAGIC = 0x324D5453          # 'S' 'T' 'M' 0x32, LE word
STM32_IMAGE_VERSION_V1 = 0x00010000

# Rewritten mask-ROM stub blob and the patchable CPU0 entry word.
STM32MP1_ROM_SIZE = 0x2_0000
ROM_STUB_ADDRESS = 0
ROM_STUB_NAME = 'stm32mp1_rom_stub.bin'
STUB_ENTRY_SLOT_OFFSET = 0x20
STUB_ENTRY_SENTINEL = 0
STUB_BLOB_ENV = 'PYQEMU_STM32MP1_ROM_STUB'

# BootAPIContext (packed, 160 bytes; D74/G2 private-model contract).
# Public TF-A STM32MP15 offsets: interface at 0/2, auth_status at 88,
# hse_clock_value_in_hz at 140, boot_partition_used_toboot at 144, in a
# 148-byte struct with reserved[3]/reserved2[2] at 68..87.  The
# private-model layout adds boot_action/stby_exit_status/
# cstby_exit_status at 76/80/84 and 12 trailing bytes past the public
# struct (148..159); the pinned BL2 reads 0/2, 0x4C, 0x58 and 0x90 only
# (module doc, D87 D4).
BOOT_API_CONTEXT_ADDR = 0x2FFC0000
BOOT_API_CONTEXT_SIZE = 160
_BOOT_ACTION_OFFSET = 76
_STBY_EXIT_STATUS_OFFSET = 80
_CSTBY_EXIT_STATUS_OFFSET = 84
_AUTH_STATUS_OFFSET = 88
_HSE_CLOCK_OFFSET = 140
_BOOT_PARTITION_OFFSET = 144

# Handoff values: the interface selector, HSE value, partition and TAMP
# indices are public TF-A/ST facts; the cold boot_action value and the
# auth_status value are D74/G2 contract values (module doc).
BOOT_API_CTX_BOOT_ACTION_COLD_BOOT_PROCESS = 0x09
BOOT_API_CTX_AUTH_NO = 0x7CFDD351       # pinned by D74/G2 (module doc)
BOOT_API_CTX_BOOT_INTERFACE_SEL_FLASH_SD = 1
BOOT_API_CTX_BOOT_INTERFACE_SEL_FLASH_EMMC = 2
BOOT_API_CTX_HSE_CLOCK_VALUE_24_MHZ = 24_000_000
BOOT_API_CTX_BOOT_PARTITION_FSBL1 = 1


@dataclasses.dataclass(frozen=True)
class Stm32Image:
    """A parsed STM32 v1 image: header fields and payload bytes."""
    magic: int
    payload_checksum: int
    header_version: int
    image_length: int
    image_entry_point: int
    load_address: int
    version_number: int
    option_flags: int
    ecdsa_algorithm: int
    binary_type: int
    payload: bytes
    header: bytes

    @property
    def load_base(self) -> int:
        """The address of the 256-byte header in the image's memory."""
        return self.load_address - STM32_IMAGE_HEADER_SIZE

    @property
    def image(self) -> bytes:
        """The loaded bytes: header directly followed by the payload."""
        return self.header + self.payload


def _u32(data: bytes, offset: int) -> int:
    return struct.unpack_from('<I', data, offset)[0]


def stm32_image_v1(data: bytes) -> Stm32Image:
    """
    Parse and validate an STM32MP15 image header v1 plus payload.

    The magic must be 'S' 'T' 'M' 0x32, the header version must have
    major version 1 (STM32MP15 uses v1; v2 is an STM32MP13 header), the
    payload must be complete and its 32-bit byte-sum checksum must match
    the header's ``payload_checksum``.  The image signature is not
    verified (D74 skips the ROM signature check).  ValueError for any
    violation.
    """
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError('the STM32 image must be bytes-like')
    data = bytes(data)
    if len(data) < STM32_IMAGE_HEADER_SIZE:
        raise ValueError(f'the STM32 image is {len(data)} bytes, shorter '
                         f'than the {STM32_IMAGE_HEADER_SIZE}-byte header')
    header = data[:STM32_IMAGE_HEADER_SIZE]
    magic = _u32(header, 0)
    if magic != STM32_IMAGE_MAGIC:
        raise ValueError(f'bad STM32 image magic {magic:#010x} '
                         f'(expected {STM32_IMAGE_MAGIC:#010x})')
    header_version = _u32(header, 72)
    major = (header_version >> 16) & 0xff
    if header_version != STM32_IMAGE_VERSION_V1:
        if major == 2:
            raise ValueError('STM32 image header v2 is not supported here; '
                             'STM32MP15 uses header v1')
        raise ValueError(f'unsupported STM32 image header version '
                         f'{header_version:#010x} (expected v1, '
                         f'{STM32_IMAGE_VERSION_V1:#010x})')
    image_length = _u32(header, 76)
    available = len(data) - STM32_IMAGE_HEADER_SIZE
    if image_length > available:
        raise ValueError(f'STM32 image payload length {image_length} '
                         f'exceeds the {available} bytes after the header')
    load_address = _u32(header, 88)
    if load_address < STM32_IMAGE_HEADER_SIZE:
        raise ValueError(f'STM32 load address {load_address:#010x} leaves '
                         f'no room for the header')
    payload = data[STM32_IMAGE_HEADER_SIZE:
                   STM32_IMAGE_HEADER_SIZE + image_length]
    payload_checksum = _u32(header, 68)
    payload_sum = sum(payload) & 0xffffffff
    if payload_checksum != payload_sum:
        raise ValueError(f'STM32 image payload checksum '
                         f'{payload_checksum:#010x} does not match the '
                         f'payload byte sum {payload_sum:#010x}')
    return Stm32Image(
        magic=magic,
        payload_checksum=payload_checksum,
        header_version=header_version,
        image_length=image_length,
        image_entry_point=_u32(header, 80),
        load_address=load_address,
        version_number=_u32(header, 96),
        option_flags=_u32(header, 100),
        ecdsa_algorithm=_u32(header, 104),
        binary_type=header[255],
        payload=payload,
        header=header,
    )


def read_stm32_v1_image(path: 'str | os.PathLike') -> Stm32Image:
    """Read and parse the STM32 v1 image at path."""
    with open(path, 'rb') as fh:
        return stm32_image_v1(fh.read())


def _u32_arg(what: str, value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f'{what} must be an int')
    if not 0 <= value <= 0xffffffff:
        raise ValueError(f'{what} {value:#x} is out of 32-bit range')
    return value


def boot_api_context(*, boot_interface_selected: int =
                     BOOT_API_CTX_BOOT_INTERFACE_SEL_FLASH_EMMC,
                     boot_interface_instance: int = 2,
                     boot_action: int =
                     BOOT_API_CTX_BOOT_ACTION_COLD_BOOT_PROCESS,
                     auth_status: int = BOOT_API_CTX_AUTH_NO,
                     hse_clock_value_in_hz: int =
                     BOOT_API_CTX_HSE_CLOCK_VALUE_24_MHZ,
                     boot_partition_used_toboot: int =
                     BOOT_API_CTX_BOOT_PARTITION_FSBL1) -> bytes:
    """
    The packed 160-byte BootAPIContext for the D74/G2 handoff (module
    doc): public TF-A STM32MP15 fields at their offsets plus the
    private-model ``boot_action``/stby/cstby fields at 76/80/84 and 12
    trailing zero bytes (the pinned BL2 reads nothing past 0x93; module
    doc, D87 D4).  The interface defaults are the SoC default (eMMC,
    instance 2); the DK2 passes SD (1) on SDMMC1 (instance 1).  The
    stby/cstby exit statuses, the SD/eMMC error counters and the
    reserved and ROM-service fields are zero.
    """
    for what, value in (
            ('boot_interface_selected', boot_interface_selected),
            ('boot_interface_instance', boot_interface_instance)):
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError(f'{what} must be an int')
        if not 0 <= value <= 0xffff:
            raise ValueError(f'{what} {value:#x} is out of 16-bit range')
    for what, value in (
            ('boot_action', boot_action),
            ('auth_status', auth_status),
            ('hse_clock_value_in_hz', hse_clock_value_in_hz),
            ('boot_partition_used_toboot', boot_partition_used_toboot)):
        _u32_arg(what, value)
    buf = bytearray(BOOT_API_CONTEXT_SIZE)
    struct.pack_into('<HH', buf, 0, boot_interface_selected,
                     boot_interface_instance)
    struct.pack_into('<I', buf, _BOOT_ACTION_OFFSET, boot_action)
    struct.pack_into('<I', buf, _STBY_EXIT_STATUS_OFFSET, 0)
    struct.pack_into('<I', buf, _CSTBY_EXIT_STATUS_OFFSET, 0)
    struct.pack_into('<I', buf, _AUTH_STATUS_OFFSET, auth_status)
    struct.pack_into('<I', buf, _HSE_CLOCK_OFFSET, hse_clock_value_in_hz)
    struct.pack_into('<I', buf, _BOOT_PARTITION_OFFSET,
                     boot_partition_used_toboot)
    return bytes(buf)


def patch_rom_stub(blob: bytes, entry_point: int) -> bytes:
    """
    The generated stub blob with the CPU0 entry point patched into
    `STUB_ENTRY_SLOT_OFFSET`.  ValueError for entry 0 (the unpatched
    sentinel), a blob that is too short, or a slot that does not carry
    the unpatched sentinel.
    """
    if not isinstance(blob, (bytes, bytearray, memoryview)):
        raise TypeError('the ROM stub blob must be bytes-like')
    blob = bytes(blob)
    end = STUB_ENTRY_SLOT_OFFSET + 4
    if len(blob) < end:
        raise ValueError(f'the ROM stub blob is {len(blob)} bytes, too '
                         f'short for the entry slot at '
                         f'{STUB_ENTRY_SLOT_OFFSET:#x}')
    _u32_arg('entry_point', entry_point)
    if entry_point == 0:
        raise ValueError('entry_point 0 is not a valid image entry point')
    current = _u32(blob, STUB_ENTRY_SLOT_OFFSET)
    if current != STUB_ENTRY_SENTINEL:
        raise ValueError(f'the ROM stub entry slot is already '
                         f'{current:#010x}, not the unpatched sentinel '
                         f'{STUB_ENTRY_SENTINEL:#x}')
    out = bytearray(blob)
    struct.pack_into('<I', out, STUB_ENTRY_SLOT_OFFSET, entry_point)
    return bytes(out)


def default_stub_path() -> str:
    """
    The generated stub blob next to the installed extension, or the
    path in ``PYQEMU_STM32MP1_ROM_STUB``.  FileNotFoundError if it is
    not found or no extension is available to locate the build tree.
    """
    env = os.environ.get(STUB_BLOB_ENV)
    if env:
        return env
    spec = importlib.util.find_spec('qemu._qemu_arm')
    if spec is None or not spec.origin:
        raise FileNotFoundError(
            f'cannot find qemu._qemu_arm to locate {ROM_STUB_NAME}; '
            f'pass stub_path= or set {STUB_BLOB_ENV}')
    build = os.path.dirname(os.path.dirname(os.path.dirname(spec.origin)))
    path = os.path.join(build, 'pyqemu', 'machines', ROM_STUB_NAME)
    if not os.path.isfile(path):
        raise FileNotFoundError(
            f'the STM32MP1 ROM stub {path} is not built; build '
            'pyqemu-stm32mp1-rom-stub or pass stub_path=')
    return path


def load_stub_blob(path: 'str | os.PathLike | None' = None) -> bytes:
    """Read the stub blob from path or `default_stub_path`."""
    if path is None:
        path = default_stub_path()
    with open(path, 'rb') as fh:
        blob = fh.read()
    if len(blob) < STUB_ENTRY_SLOT_OFFSET + 4:
        raise ValueError(f'{path}: {len(blob)} bytes is too short for the '
                         'STM32MP1 ROM stub')
    return blob


def _boot_target(m, construction, view_id):
    """
    The view the handoff loads into: the CPU's ``view_id`` view, or the
    system memory only when the machine has no views at all.
    ValueError when the machine has views but the named view is
    missing, so a typo cannot load into unassigned system memory.
    """
    if construction is not None:
        views = getattr(construction, 'views', None)
        if views is not None:
            if view_id in views:
                return views[view_id]
            if views:
                names = ', '.join(sorted(views))
                raise ValueError(f'view {view_id!r} is not in the '
                                 f'machine (available views: {names})')
    return m.memory


def _load_boot_memory(m, target, name: str, addr: int,
                      data: bytes) -> None:
    """
    Load a RAM or ROM address range of ``target`` as a QEMU ROM blob
    (`pyqemu.board.Machine.load_data`; D87 D5(b), D89): written at
    machine-ready and again at every system reset, so a guest reset
    re-enters the fresh stub, image and context (the boot ROM is
    read-only to the guest, a ROM blob is not; SYSRAM is reached through
    the ETZPC TZMA1 port, which treats the loader's unspecified
    attributes as secure).
    """
    m.load_data(target, data, address=addr, name=name)


def _rom_size(construction, override: 'int | None') -> int:
    """The ROM size for the stub bound check (override, region, default)."""
    if override is not None:
        value = override
    else:
        value = None
        if construction is not None:
            regions = getattr(construction, 'regions', None)
            if regions:
                rom = regions.get('rom')
                size = getattr(rom, 'size', None)
                if isinstance(size, int) and not isinstance(size, bool):
                    value = size
        if value is None:
            value = STM32MP1_ROM_SIZE
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f'ROM size must be a positive int, not {value!r}')
    return value


def handoff_boot(m, construction,
                 image: 'bytes | bytearray | memoryview | str | os.PathLike',
                 *, stub_blob: 'bytes | bytearray | memoryview | None' = None,
                 stub_path: 'str | os.PathLike | None' = None,
                 view_id: str = 'secure',
                 context: 'bytes | None' = None,
                 rom_size: 'int | None' = None) -> Stm32Image:
    """
    Load the rewritten mask-ROM stub and an STM32 v1 image into the
    machine (module doc; D74 2(a'), G2) as ROM blobs reloaded at every
    system reset (D87 D5(b), D89: `pyqemu.board.Machine.load_data`, so
    inside the construction hook only).

    ``image`` is the STM32 image bytes or a path; ``stub_blob`` is the
    unpatched generated stub, or ``stub_path``/`default_stub_path` is
    read.  The machine's ``view_id`` view (the CPU's secure view for the
    DK2, falling back to the system memory only when the machine has no
    views) receives the stub at `ROM_STUB_ADDRESS`, the image at
    `Stm32Image.load_base` (its header; the payload is at
    ``load_address``), and the BootAPIContext at
    `BOOT_API_CONTEXT_ADDR`, as the ROM blobs named `BOOT_BLOB_NAMES`.
    ``rom_size`` bounds the stub blob
    (default: the ``rom`` region's size, else `STM32MP1_ROM_SIZE`).

    Every range check runs before any write: the stub must fit the ROM,
    the image must not wrap the 32-bit space, must have a non-zero
    entry point inside the loaded image, and must not overlap the stub
    or BootAPIContext.  Returns the parsed image.
    """
    if isinstance(image, (str, os.PathLike)):
        with open(image, 'rb') as fh:
            raw = fh.read()
    elif isinstance(image, (bytes, bytearray, memoryview)):
        raw = bytes(image)
    else:
        raise TypeError('image must be bytes-like or a path')
    parsed = stm32_image_v1(raw)
    if stub_blob is None:
        stub_blob = load_stub_blob(stub_path)
    if not isinstance(stub_blob, (bytes, bytearray, memoryview)):
        raise TypeError('the ROM stub blob must be bytes-like')
    stub_bytes = bytes(stub_blob)
    if len(stub_bytes) < STUB_ENTRY_SLOT_OFFSET + 4:
        raise ValueError(f'the ROM stub blob is {len(stub_bytes)} bytes, '
                         f'too short for the entry slot at '
                         f'{STUB_ENTRY_SLOT_OFFSET:#x}')
    if context is None:
        context = boot_api_context()
    elif not isinstance(context, (bytes, bytearray, memoryview)):
        raise TypeError('context must be bytes-like')
    context = bytes(context)
    if len(context) != BOOT_API_CONTEXT_SIZE:
        raise ValueError(f'BootAPIContext is {len(context)} bytes, '
                         f'expected {BOOT_API_CONTEXT_SIZE}')
    entry = _u32_arg('image entry point', parsed.image_entry_point)
    load_base = parsed.load_base
    load_end = load_base + len(parsed.image)
    stub_start = ROM_STUB_ADDRESS
    stub_end = stub_start + len(stub_bytes)
    size = _rom_size(construction, rom_size)
    if stub_start < 0 or stub_end > size:
        raise ValueError(f'the ROM stub [{stub_start:#x}, {stub_end:#x}) '
                         f'does not fit the ROM size {size:#x}')
    if load_end > 0x1_0000_0000:
        raise ValueError(f'the STM32 image at {load_base:#x} wraps the '
                         '32-bit address space')
    if entry == 0 or not load_base <= entry < load_end:
        raise ValueError(f'the image entry point {entry:#x} is not '
                         f'inside the loaded image [{load_base:#x}, '
                         f'{load_end:#x})')
    if load_base < stub_end and stub_start < load_end:
        raise ValueError(f'the STM32 image [{load_base:#x}, '
                         f'{load_end:#x}) overlaps the ROM stub '
                         f'[{stub_start:#x}, {stub_end:#x})')
    ctx_end = BOOT_API_CONTEXT_ADDR + BOOT_API_CONTEXT_SIZE
    if load_base < ctx_end and BOOT_API_CONTEXT_ADDR < load_end:
        raise ValueError(f'the STM32 image [{load_base:#x}, '
                         f'{load_end:#x}) overlaps BootAPIContext at '
                         f'{BOOT_API_CONTEXT_ADDR:#x}')
    target = _boot_target(m, construction, view_id)
    blob = patch_rom_stub(stub_bytes, entry)
    _load_boot_memory(m, target, BOOT_BLOB_NAMES[0], ROM_STUB_ADDRESS, blob)
    _load_boot_memory(m, target, BOOT_BLOB_NAMES[1], load_base,
                      parsed.image)
    _load_boot_memory(m, target, BOOT_BLOB_NAMES[2], BOOT_API_CONTEXT_ADDR,
                      context)
    return parsed
