# SPDX-License-Identifier: GPL-2.0-or-later
"""
pyqemu.regblock: the descriptor of the generic register block (U257).

The ``svd_stub`` implementation of a device (machine-definition-schema.md
sections 2.4, 4.4, 5 and 7) is the fork's ``pyqemu-regblock`` sysbus
device: a QEMU Register API block whose layout comes from a
construction-time descriptor (OC4-B).  This module computes that
descriptor from the frozen IR; `pyqemu.board.Machine.add_register_block`
hands it to the device inside ``build(m)``.  No SVD is parsed at runtime
and no Python runs on a guest access (D18), except on a register with
per-register/field runtime hooks (OC6-B, the explicit D18 exception,
``qemu:U266``; see "Runtime hooks" below).

The rules are those of `pyqemu.overrides.RegisterDispatcher`, through
`pyqemu.overrides.register_rules`: the C block and the Python model
share one rule set.  Read-only, write-only, one-to-clear
and clear-on-read bits are Register API masks; registers must not
overlap (`RegisterConflictError`, the whole block); ``reset`` is masked
to the register width and ``reset_mask`` is not applied (``qemu:D39``
option A).  A register with any other access or action on bits no
``replace`` hook covers is *unmodelled* (``qemu:D40`` option B): it is
left out of `RegBlockDescriptor.registers`, so the C block answers an
access to it as an uncovered one (D3: reads 0, ignores the write, the
OC2 rate-limited ``LOG_GUEST_ERROR`` warning, ``MEMTX_OK``), exactly as
`RegisterDispatcher` models it; its hooks are left out too.  The rest
of the block is built as usual.  `RegBlockDescriptor.diagnostics` lists
one ``REG-UNMODELLED`` warning per field or register remainder at
fault (``at`` its canonical path) and one ``REG-HOOK-UNBOUND`` warning
per dropped hook; the C device needs no change for this.

Sources
-------

- a `DeviceNode`: the preferred source, and the only one with hooks.
  Its ``impl`` must be ``svd_stub`` (`SchemaError` otherwise).  When it
  has a runtime hook, its hooks are validated by
  `pyqemu.overrides.validate_hooks` (a device-level runtime hook is
  `UnsupportedHookError`, as for any C block) and its register/field
  runtime hooks go into the descriptor.  The device id names the block
  in diagnostics.
- a `pyqemu.svd.SvdPeripheral`: its register block, with the
  peripheral's ``base`` as the origin of its address blocks.
- a bare `RegisterBlock`: allowed for blocks that are not (yet) joined
  to a device node.  A block carries no hooks and no ``impl``, so the
  caller guarantees that the device it stands for is ``svd_stub``;
  passing ``node.registers`` instead of ``node`` skips that check and
  leaves out the node's hooks.  ``block.peripheral`` names it in
  diagnostics.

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

Runtime hooks (U266, OC6-B)
---------------------------

A runtime hook of the node that targets a register or a field (a
`pyqemu.ir.Hook`, unchanged: ``mode`` ``before``, ``replace``,
``after`` or ``observe``) becomes a `RegHook` of the descriptor, and
its register gets ``REG_*`` flags: `REG_HOOKED` and one bit per
attachment point it needs.  As in the dispatcher, the bits a
``replace`` hook covers get no Register API mask (and may carry a
non-native rule), and two ``replace`` hooks on one target are
`UnsupportedHookError`.  `pyqemu.board.Machine.add_register_block`
builds a `RegisterHooks` from the descriptor (importing the callables,
at construction time) and binds it to the device.  The device calls it
from the Register API callbacks of the hooked registers only, once per
attachment point (the "before" read in the device's read, then
``post_read``; ``pre_write``, ``post_write``); registers without hooks,
and every register of a block without hooks, run no Python.  Order,
values and results are those of `RegisterDispatcher` (``before``,
default, ``replace``, ``after``, ``observe``; register hooks before
field hooks), and so is the callback boundary: BQL and GIL held, only
``ctx.state`` and pure Python helpers, no QEMU or `pyqemu.board` call
(refused), `BaseException` caught, and a failure becomes the access's
MemTxResult (a `PeripheralAccessError` keeps its result, anything else
is ``MEMTX_ERROR``).  Every device reset gives each hook a fresh
``state``.

The rate-limited warning sink of uncovered accesses (``qemu:U259``) and
the VMState table with its descriptor check (``qemu:U261``) are in the
device (pyqemu/qemu/pyqemu-regblock.c).  The hooks' ``state`` is not in
the VMState table: only the register storage migrates.

The module imports only `pyqemu.ir`, `pyqemu.overrides`,
`pyqemu.peripheral` and `pyqemu.svd` (pure Python) and has no module
level mutable state (D1, OC11): a `RegisterHooks` owns its hook state.
"""

import sys
from collections.abc import Callable
from dataclasses import dataclass

from .ir import (
    DeviceNode, Diagnostic, Field, FrozenValue, Hook, MachineIR, Register,
    RegisterBlock, RegisterSchemaError, SchemaError, UnsupportedHookError,
)
from .overrides import (
    HookFailure, _put_hook, _qname, _run_hook, import_callable,
    register_rules, replace_keys, unbound_hooks, validate_hooks,
)
from .peripheral import MEMTX_ERROR, MEMTX_OK
from .svd import SvdPeripheral

__all__ = ('RegSpec', 'RegHook', 'RegBlockDescriptor', 'RegisterHooks',
           'descriptor', 'REG_HOOKED', 'REG_HOOK_BEFORE',
           'REG_HOOK_REPLACE', 'REG_HOOK_AFTER', 'PHASE_READ_BEFORE',
           'PHASE_POST_READ', 'PHASE_PRE_WRITE', 'PHASE_POST_WRITE')

# enum device_endian (system/memory.h)
_ENDIAN = {'big': 1, 'little': 2}

# PyqemuRegSpec.flags (pyqemu-regblock.h)
REG_HOOKED = 1 << 0
REG_HOOK_BEFORE = 1 << 1
REG_HOOK_REPLACE = 1 << 2
REG_HOOK_AFTER = 1 << 3
_MODE_FLAG = {'before': REG_HOOK_BEFORE, 'replace': REG_HOOK_REPLACE,
              'after': REG_HOOK_AFTER, 'observe': REG_HOOK_AFTER}

# enum PyqemuRegHookPhase (pyqemu-regblock.h)
PHASE_READ_BEFORE = 0
PHASE_POST_READ = 1
PHASE_PRE_WRITE = 2
PHASE_POST_WRITE = 3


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
    flags: int = 0


@dataclass(frozen=True)
class RegHook(FrozenValue):
    """
    One runtime register/field hook of a descriptor (U266): the IR
    ``hook``, the ``index`` of its register in the descriptor, the IR
    ``register`` and, for a field hook, the IR ``field``.
    """

    hook: Hook
    index: int
    register: Register
    field: Field | None = None


@dataclass(frozen=True)
class RegBlockDescriptor(FrozenValue):
    """
    The construction-time descriptor of one ``pyqemu-regblock``: one
    MMIO region ``name`` (the block id) of ``size`` bytes, ``endian``
    ``"little"`` or ``"big"``, its registers sorted by offset, and
    ``device``, the device id that prefixes the device's log messages
    (as `RegisterDispatcher`'s diagnostics), and ``hooks``, its runtime
    register/field hooks in validation order (U266; empty: no register
    has ``flags``, the device's no-hook fast path).  ``diagnostics``
    are the construction warnings of the block (D40 B, module doc):
    ``REG-UNMODELLED`` for every field or register remainder that left
    its register out of ``registers``, then ``REG-HOOK-UNBOUND`` for
    every hook left out with it; empty when every register is modelled.
    They are not passed to the device.
    """

    name: str
    size: int
    endian: str
    registers: tuple[RegSpec, ...]
    device: str
    hooks: tuple[RegHook, ...] = ()
    diagnostics: tuple[Diagnostic, ...] = ()

    def c_specs(self) -> list:
        """The register tuples of the extension's _regblock_configure()."""
        return [(r.name, r.offset, r.width, r.reset, r.ro, r.wo, r.w1c,
                 r.cor, r.flags) for r in self.registers]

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
    not ``svd_stub`` or has no register block; for one with a runtime
    hook, the errors of `pyqemu.overrides.validate_hooks`
    (`UnsupportedHookError`, `UnknownReferenceError`,
    `DuplicateNameError`) and `UnsupportedHookError` for two
    ``replace`` hooks on one target; `RegisterSchemaError`
    for a bad width, endianness, size or origin, or a register (modelled
    or not) outside the region; `RegisterConflictError` for overlapping
    registers.  A non-native rule is no error (D40 B): its register is
    left out with a diagnostic (module doc).
    """
    bindings = ()
    if isinstance(source, DeviceNode):
        if source.impl != 'svd_stub':
            raise SchemaError(f'{source.id}: impl is {source.impl!r}, not '
                              f'svd_stub', at=source.id)
        if source.registers is None:
            raise SchemaError(f'{source.id}: no register block',
                              at=source.id)
        if any(getattr(h, 'phase', None) == 'runtime'
               for h in source.hooks):
            # a device hook targets only its own device: the node alone
            bindings = tuple(
                b for b in validate_hooks(MachineIR(
                    source.id, '', devices=(source,)))
                if b.hook.phase == 'runtime')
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
    rules = register_rules(block, device, replaced=replace_keys(bindings))
    masks = rules.masks
    if size is None:
        size = _extent(block, origin, at)
    if not _uint(size) or not 0 < size < (1 << 64) - 1:
        raise RegisterSchemaError(f'{at}: region size {size!r} is not a '
                                  f'positive int below 2**64 - 1', at=at)
    for r in sorted(block.registers, key=lambda r: r.offset):
        if r.offset + r.width // 8 > size:
            path = f'{at}.{_qname(r)}'
            raise RegisterSchemaError(f'{path}: lies outside the region '
                                      f'(size {size:#x})', at=path)
    index = {m.name: i for i, m in enumerate(masks)}
    irregs = {_qname(r): r for r in block.registers}
    flags = [0] * len(masks)
    hooks = []
    for b in bindings:
        if b.register not in index:
            continue    # an unmodelled register: REG-HOOK-UNBOUND
        i = index[b.register]
        flags[i] |= REG_HOOKED | _MODE_FLAG[b.hook.mode]
        reg = irregs[b.register]
        fld = None
        if b.field is not None:
            fld = next(f for f in reg.fields if f.name == b.field)
        hooks.append(RegHook(b.hook, i, reg, fld))
    return RegBlockDescriptor(
        name=block.id, size=size, endian=block.endian,
        registers=tuple(RegSpec(m.name, m.offset, m.width, m.reset, m.ro,
                                m.wo, m.w1c, m.cor, flags[i])
                        for i, m in enumerate(masks)),
        device=device, hooks=tuple(hooks),
        diagnostics=rules.diagnostics + unbound_hooks(
            bindings, frozenset(rules.unmodelled)))


class RegisterHooks:
    """
    The runtime hooks of one hooked register block (U266): what the
    device calls, through the extension's binding, at each attachment
    point of a guest access to a hooked register (module doc).  Built
    from a descriptor with hooks; ``resolver`` turns a callable path
    into a callable (default `pyqemu.overrides.import_callable`, at
    construction).  It owns the per-hook ``state`` dicts: two blocks
    share nothing (D1).

    ``failures`` counts the hook failures (each one fails its access
    with its MemTxResult), ``last_failure`` is the latest
    `pyqemu.overrides.HookFailure`; the first is also written to
    stderr.
    """

    def __init__(self, desc: RegBlockDescriptor, *,
                 resolver: Callable[[str], Callable] = import_callable):
        if not isinstance(desc, RegBlockDescriptor) or not desc.hooks:
            raise ValueError('RegisterHooks needs a descriptor with hooks')
        self.device = desc.device
        self.failures = 0
        self.last_failure: HookFailure | None = None
        self._state: dict = {}
        self._hooks: dict = {}
        self._regs: dict = {}
        for h in desc.hooks:
            fn = resolver(h.hook.callable)
            if not callable(fn):
                raise UnsupportedHookError(
                    f'{h.hook.callable!r} did not resolve to a callable',
                    at=h.hook.target)
            self._state[h.hook.id] = {}
            self._regs[h.index] = h.register
            modes = self._hooks.setdefault(
                h.index, {m: [] for m in _MODE_FLAG})
            modes[h.hook.mode].append((h.hook, h.field, fn))
        # register hooks before field hooks, else in declaration order
        for modes in self._hooks.values():
            for hooks in modes.values():
                hooks.sort(key=lambda h: h[1] is not None)

    def reset(self) -> None:
        """A fresh, empty ``state`` for every hook (device reset)."""
        for k in self._state:
            self._state[k] = {}

    def hook_state(self, hook_id: str) -> dict:
        """The ``state`` dict of the hook ``hook_id``."""
        return self._state[hook_id]

    def _fail(self, failure: HookFailure) -> None:
        self.failures += 1
        self.last_failure = failure
        if self.failures == 1:
            try:
                sys.stderr.write(
                    f'pyqemu: {self.device}: register hook '
                    f'{failure.hook_id} ({failure.mode}) failed the access: '
                    f'{failure.error}: {failure.message} (further failures '
                    f'are counted only)\n')
            except BaseException:   # pylint: disable=broad-except
                pass

    # pylint: disable-next=too-many-arguments,too-many-positional-arguments
    def access(self, phase: int, index: int, offset: int, size: int,
               is_write: bool, data: int, stored: int,
               value: int) -> tuple[int, int]:
        """
        Run the hooks of one attachment point (``PHASE_*``) of an access
        to register ``index`` and return (MemTxResult, value): the
        phase's result (pyqemu-regblock.h, enum PyqemuRegHookPhase), or
        on failure the value so far.  ``value`` is the phase's input,
        ``data`` the register value of a write before any mask,
        ``stored`` the value before the access.  Never raises.
        """
        cur = value
        try:
            hooks = self._hooks[index]
            reg = self._regs[index]
            if phase == PHASE_READ_BEFORE:
                steps = (('before', stored, False),)
            elif phase == PHASE_POST_READ:
                steps = (('replace', None, True), ('after', None, True),
                         ('observe', None, False))
            elif phase == PHASE_PRE_WRITE:
                steps = (('before', data, False), ('replace', data, True))
            elif phase == PHASE_POST_WRITE:
                steps = (('after', None, True), ('observe', None, False))
            else:
                raise ValueError(f'unknown hook phase {phase!r}')
            for mode, val, put in steps:
                for hook, fld, fn in hooks[mode]:
                    ok, ret = _run_hook(self.device, self._state, hook, fld,
                                        fn, reg, offset, size, is_write,
                                        cur if val is None else val, stored)
                    if not ok:
                        self._fail(ret[1])
                        return ret[0], cur
                    if put and ret is not None:
                        cur = _put_hook(fld, cur, ret)
            return MEMTX_OK, cur
        except BaseException:   # pylint: disable=broad-except
            # a fault of the runner itself (not of a hook): still no raise
            self.failures += 1
            return MEMTX_ERROR, cur
