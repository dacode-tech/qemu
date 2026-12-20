# SPDX-License-Identifier: GPL-2.0-or-later
"""
pyqemu.regblock: the descriptor of the generic register block (U257).

The ``svd_stub`` implementation of a device (machine-definition-schema.md
sections 2.4, 4.4, 5 and 7) is the fork's ``pyqemu-regblock`` sysbus
device: a QEMU Register API block whose layout comes from a
construction-time descriptor (OC4-B).  This module computes that
descriptor from the frozen IR; `pyqemu.board.Machine.add_register_block`
hands it to the device inside ``build(m)``.  No SVD is parsed at runtime
and no Python runs on a guest access (D18).

The rules are those of `pyqemu.overrides.RegisterDispatcher` without
hooks, through `pyqemu.overrides.register_masks`: the C block and the
Python model share one rule set.  Read-only, write-only, one-to-clear
and clear-on-read bits are Register API masks; any other access or
action is `RegisterSchemaError` at construction time; registers must not
overlap (`RegisterConflictError`); ``reset`` is masked to the register
width and ``reset_mask`` is not applied (open as ``qemu:D39``).

Sources
-------

- a `DeviceNode`: the preferred source.  Its ``impl`` must be
  ``svd_stub`` (`SchemaError` otherwise) and it must carry no runtime
  hook (`UnsupportedHookError`: per-register/field Python hooks are
  ``qemu:U266``).  The device id names the block in diagnostics.
- a `pyqemu.svd.SvdPeripheral`: its register block, with the
  peripheral's ``base`` as the origin of its address blocks.
- a bare `RegisterBlock`: allowed for blocks that are not (yet) joined
  to a device node.  A block carries no hooks and no ``impl``, so the
  caller guarantees that the device it stands for is ``svd_stub`` and
  has no runtime hook; passing ``node.registers`` instead of ``node``
  skips both checks.  ``block.peripheral`` names it in diagnostics.

Region size
-----------

``size=`` sets it.  Otherwise it is the end of the furthest register
(register offsets are relative to the block's origin) or address
block.  `AddressBlock.base` is absolute (the SVD importer stores the
peripheral base plus the block offset), so an address block counts only
relative to a known origin: ``origin=``, or the base of an
`SvdPeripheral`.  A block with address blocks and no origin is
`RegisterSchemaError` unless ``size=`` is given; the origin is never
guessed (the first address block need not start at offset 0).  An
address block below the origin is `RegisterSchemaError`.

Not here: runtime per-register/field Python hooks (``qemu:U266``); the
rate-limited warning sink of uncovered accesses (``qemu:U259``) and the
VMState table with its descriptor check (``qemu:U261``) are in the
device (pyqemu/qemu/pyqemu-regblock.c).

The module imports only `pyqemu.ir`, `pyqemu.overrides` and
`pyqemu.svd` (pure Python) and has no module level mutable state (D1,
OC11).
"""

from dataclasses import dataclass

from .ir import (
    DeviceNode, FrozenValue, RegisterBlock, RegisterSchemaError,
    SchemaError, UnsupportedHookError,
)
from .overrides import register_masks
from .svd import SvdPeripheral

__all__ = ('RegSpec', 'RegBlockDescriptor', 'descriptor')

# enum device_endian (system/memory.h)
_ENDIAN = {'big': 1, 'little': 2}


@dataclass(frozen=True)
class RegSpec(FrozenValue):
    """One register of a descriptor; ``width`` in bits."""

    name: str
    offset: int
    width: int
    reset: int
    ro: int
    wo: int
    w1c: int
    cor: int


@dataclass(frozen=True)
class RegBlockDescriptor(FrozenValue):
    """
    The construction-time descriptor of one ``pyqemu-regblock``: one
    MMIO region ``name`` (the block id) of ``size`` bytes, ``endian``
    ``"little"`` or ``"big"``, its registers sorted by offset, and
    ``device``, the device id that prefixes the device's log messages
    (as `RegisterDispatcher`'s diagnostics).
    """

    name: str
    size: int
    endian: str
    registers: tuple[RegSpec, ...]
    device: str

    def c_specs(self) -> list:
        """The register tuples of the extension's _regblock_configure()."""
        return [(r.name, r.offset, r.width, r.reset, r.ro, r.wo, r.w1c,
                 r.cor) for r in self.registers]

    @property
    def endianness(self) -> int:
        """QEMU's enum device_endian value of ``endian``."""
        return _ENDIAN[self.endian]


def _uint(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= 0


def _extent(block: RegisterBlock, origin: int | None, at: str) -> int:
    end = 0
    if block.address_blocks and origin is None:
        raise RegisterSchemaError(
            f'{at}: the address blocks are absolute and the origin is '
            f'unknown; pass size= or origin=', at=at)
    for b in block.address_blocks:
        if b.base < origin:
            raise RegisterSchemaError(
                f'{at}: address block {b.base:#x} lies below the origin '
                f'{origin:#x}', at=at)
        end = max(end, b.base - origin + b.size)
    for r in block.registers:
        end = max(end, r.offset + r.width // 8)
    return end


def descriptor(source: DeviceNode | SvdPeripheral | RegisterBlock, *,
               size: int | None = None,
               origin: int | None = None) -> RegBlockDescriptor:
    """
    The descriptor of ``source`` (see the module doc for the sources and
    the region size rule).  ``origin`` is the absolute address of
    register offset 0, used only to derive the default size from
    absolute address blocks.  `SchemaError` for a `DeviceNode` that is
    not ``svd_stub`` or has no register block; `UnsupportedHookError`
    for one with a runtime hook (``qemu:U266``); `RegisterSchemaError`
    for a bad width, endianness, size or origin, or a non-native rule;
    `RegisterConflictError` for overlapping registers.
    """
    if isinstance(source, DeviceNode):
        if source.impl != 'svd_stub':
            raise SchemaError(f'{source.id}: impl is {source.impl!r}, not '
                              f'svd_stub', at=source.id)
        runtime = [h.id for h in source.hooks if h.phase == 'runtime']
        if runtime:
            raise UnsupportedHookError(
                f'{source.id}: runtime register/field hooks on a C '
                f'register block are not implemented yet (qemu:U266): '
                f'{", ".join(runtime)}', at=source.id)
        if source.registers is None:
            raise SchemaError(f'{source.id}: no register block',
                              at=source.id)
        block = source.registers
        device = source.id
    elif isinstance(source, SvdPeripheral):
        block = source.registers
        device = block.peripheral
        if origin is None:
            origin = source.base
    elif isinstance(source, RegisterBlock):
        block = source
        device = source.peripheral
    else:
        raise TypeError('source must be a DeviceNode, an SvdPeripheral or '
                        'a RegisterBlock')
    at = f'{device}.registers'
    if origin is not None and not _uint(origin):
        raise RegisterSchemaError(f'{at}: origin {origin!r} is not a '
                                  f'non-negative int', at=at)
    if block.endian not in _ENDIAN:
        raise RegisterSchemaError(f'{at}: endian {block.endian!r} is not '
                                  f'little or big', at=at)
    for r in block.registers:
        if r.width not in (8, 16, 32, 64):
            raise RegisterSchemaError(f'{at}.{r.name}: width {r.width} is '
                                      f'not 8, 16, 32 or 64', at=at)
        if r.offset < 0:
            raise RegisterSchemaError(f'{at}.{r.name}: negative offset',
                                      at=at)
    masks = register_masks(block, device)
    if size is None:
        size = _extent(block, origin, at)
    if not _uint(size) or not 0 < size < (1 << 64) - 1:
        raise RegisterSchemaError(f'{at}: region size {size!r} is not a '
                                  f'positive int below 2**64 - 1', at=at)
    for m in masks:
        if m.offset + m.width // 8 > size:
            raise RegisterSchemaError(f'{m.path}: lies outside the region '
                                      f'(size {size:#x})', at=m.path)
    return RegBlockDescriptor(
        name=block.id, size=size, endian=block.endian,
        registers=tuple(RegSpec(m.name, m.offset, m.width, m.reset, m.ro,
                                m.wo, m.w1c, m.cor) for m in masks),
        device=device)
