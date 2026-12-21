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
device (pyqemu/qemu/pyqemu-regblock.c).

Hook-state migration (``qemu:U280``, signed ``qemu:D41`` option C)
------------------------------------------------------------------

A hook callable declares the part of its ``ctx.state`` that migrates
with the register block, with the `migrate_state` decorator::

    @migrate_state(count=int, armed=bool, name=str, raw=bytes)
    def hook(ctx): ...

The declared keys are ``state`` keys (non-empty str), each with one of
the types ``int``, ``bool``, ``str``, ``bytes`` (an ``int`` is any
Python int, never a ``bool``).  The declaration is read when
`RegisterHooks` imports the callables (a bad one is
`UnsupportedHookError` before QEMU is touched) and applies to every hook
that uses the callable, each with its own state.  Its canonical text,
`RegisterHooks.state_schema`, goes into the C block's descriptor
fingerprint, so a destination whose declarations differ refuses the
stream like one of another layout.  The rule:

- **Declared hooks migrate.**  At save, `RegisterHooks.capture_state`
  encodes, per declared hook, the declared keys present in its state
  (canonical JSON; ``bytes`` as hex).  A declared hook whose state has
  an undeclared key, or a declared key of another type, fails the
  capture with `HookStateError`, which fails the migration (the source
  keeps running, nothing is lost silently).
- **Restore is all or nothing.**  At load, after the register storage
  of the same block, `RegisterHooks.restore_state` decodes and checks
  everything (the hook ids, keys and types against the declarations, no
  duplicate key) before it changes anything; then every hook gets a
  fresh state, as at a reset, holding the restored keys of a declared
  hook.  A malformed or mismatched stream is `HookStateError`, which
  fails the incoming migration and leaves the hooks' state as it was.
- **Undeclared hooks do not migrate.**  A hook whose callable declares
  nothing has a fresh state on the destination, as after a device reset
  (the reset rule of U266).  A block without any declaration migrates
  exactly as before (no hook-state data in the stream, the U261
  fingerprint).

The module imports only `pyqemu.ir`, `pyqemu.overrides`,
`pyqemu.peripheral` and `pyqemu.svd` (pure Python) and has no module
level mutable state (D1, OC11): a `RegisterHooks` owns its hook state.
"""

import json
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
           'HookStateError', 'migrate_state', 'HOOK_STATE_MAX',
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

# U280: the attribute migrate_state sets, the declarable types and the
# largest encoded hook state (PRB_HS_MAX in pyqemu-regblock.c)
_STATE_ATTR = '__pyqemu_migrate_state__'
_STATE_TYPES = {int: 'int', bool: 'bool', str: 'str', bytes: 'bytes'}
HOOK_STATE_MAX = 1 << 20


class HookStateError(ValueError):
    """
    The declared hook state of a register block cannot be captured or
    restored (U280): a state that does not fit its declaration, or an
    incoming hook state that is malformed or of other declarations.
    """


def _decl_problem(decl) -> str | None:
    """Why decl is no valid {key: type} declaration, or None (U280)."""
    if not isinstance(decl, dict) or not decl:
        return 'it needs at least one key=type'
    for key, typ in decl.items():
        if not isinstance(key, str) or not key:
            return f'the key {key!r} is not a non-empty str'
        # identity, not "in": an unhashable value must not raise here
        if not any(typ is t for t in _STATE_TYPES):
            return (f'{key}={typ!r} is not one of int, bool, str, '
                    f'bytes')
    return None


def migrate_state(**fields) -> Callable:
    """
    Decorator: the hook callable declares the ``ctx.state`` keys that
    migrate with its register block (module doc, U280), each with its
    type, one of ``int``, ``bool``, ``str``, ``bytes``.  At least one
    key, no empty key.  `TypeError` for a bad declaration (any value,
    hashable or not); the callable is returned unchanged but for the
    declaration attribute.
    """
    why = _decl_problem(fields)
    if why is not None:
        raise TypeError(f'migrate_state(): {why}')
    decl = dict(fields)

    def mark(fn):
        setattr(fn, _STATE_ATTR, decl)
        return fn
    return mark


def _declaration(hook: Hook, fn: Callable) -> dict | None:
    """
    The checked {key: type} declaration of fn, or None (U280).  A
    declaration attribute that `migrate_state` would refuse (set by
    hand) is `UnsupportedHookError`, never another exception.
    """
    decl = getattr(fn, _STATE_ATTR, None)
    if decl is None:
        return None
    why = _decl_problem(decl)
    if why is not None:
        raise UnsupportedHookError(
            f'{hook.callable!r}: bad hook-state declaration: {why}',
            at=hook.target)
    return dict(decl)


def _depth_ok(data: bytes, limit: int) -> bool:
    """
    Whether the JSON text data nests no deeper than limit arrays or
    objects, without recursion (U280): json.loads recurses per level,
    and the restore runs in the incoming-migration coroutine, on a
    small coroutine stack where a deep blob would overflow it before
    Python's own recursion limit.  Brackets inside strings (with their
    escapes) do not count.  Linear in len(data).
    """
    depth = 0
    in_str = esc = False
    for c in data:
        if in_str:
            if esc:
                esc = False
            elif c == 0x5c:         # backslash
                esc = True
            elif c == 0x22:         # quote
                in_str = False
        elif c == 0x22:
            in_str = True
        elif c in (0x5b, 0x7b):     # [ {
            depth += 1
            if depth > limit:
                return False
        elif c in (0x5d, 0x7d):     # ] }
            depth -= 1
    return True


def _typed(value, typ) -> bool:
    if typ is int:
        return isinstance(value, int) and not isinstance(value, bool)
    return type(value) is typ   # pylint: disable=unidiomatic-typecheck


def _no_dup(pairs):
    out = {}
    for k, v in pairs:
        if k in out:
            raise HookStateError(f'duplicate key {k!r} in the hook state')
        out[k] = v
    return out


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

    The hooks whose callables carry a `migrate_state` declaration have
    their state migrated (U280, module doc): `state_schema` is the
    declaration text for the descriptor fingerprint, `capture_state` and
    `restore_state` are what the device calls at save and load.
    """

    def __init__(self, desc: RegBlockDescriptor, *,
                 resolver: Callable[[str], Callable] = import_callable):
        if not isinstance(desc, RegBlockDescriptor) or not desc.hooks:
            raise ValueError('RegisterHooks needs a descriptor with hooks')
        self.device = desc.device
        self.failures = 0
        self.last_failure: HookFailure | None = None
        self._state: dict = {}
        self._decl: dict = {}
        self._hooks: dict = {}
        self._regs: dict = {}
        for h in desc.hooks:
            fn = resolver(h.hook.callable)
            if not callable(fn):
                raise UnsupportedHookError(
                    f'{h.hook.callable!r} did not resolve to a callable',
                    at=h.hook.target)
            decl = _declaration(h.hook, fn)
            if decl is not None:
                self._decl[h.hook.id] = decl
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

    @property
    def state_schema(self) -> str | None:
        """
        The canonical text of the hooks' state declarations (U280): JSON
        ``{hook id: {key: type name}}`` with sorted keys and no spaces,
        or None when no hook declares state.  It goes into the C block's
        descriptor fingerprint.
        """
        if not self._decl:
            return None
        # (every declaration was checked by _declaration at construction)
        return json.dumps(
            {hid: {k: _STATE_TYPES[t] for k, t in decl.items()}
             for hid, decl in self._decl.items()},
            sort_keys=True, separators=(',', ':'))

    def capture_state(self) -> bytes:
        """
        The declared hook state as bytes (U280, module doc): canonical
        JSON ``{hook id: {key: value}}`` of every declared hook, with the
        declared keys present in its state (``bytes`` as hex).
        `HookStateError` if no hook declares state, if a declared hook's
        state has an undeclared key or a value of another type, or if
        the result exceeds `HOOK_STATE_MAX` bytes.
        """
        if not self._decl:
            raise HookStateError(f'{self.device}: no hook declares state')
        out = {}
        for hid, decl in self._decl.items():
            state = self._state[hid]
            if not isinstance(state, dict):
                raise HookStateError(f'{self.device}: hook {hid}: the state '
                                     f'is not a dict')
            enc = {}
            for key, value in state.items():
                if key not in decl:
                    raise HookStateError(
                        f'{self.device}: hook {hid}: state key {key!r} is '
                        f'not declared')
                typ = decl[key]
                if not _typed(value, typ):
                    raise HookStateError(
                        f'{self.device}: hook {hid}: state key {key!r} is '
                        f'{type(value).__name__}, declared '
                        f'{_STATE_TYPES[typ]}')
                enc[key] = value.hex() if typ is bytes else value
            out[hid] = enc
        try:
            data = json.dumps(out, sort_keys=True, separators=(',', ':'),
                              ensure_ascii=True).encode('ascii')
        except ValueError as e:     # an int beyond the str conversion limit
            raise HookStateError(f'{self.device}: {e}') from None
        if len(data) > HOOK_STATE_MAX:
            raise HookStateError(f'{self.device}: the hook state of '
                                 f'{len(data)} bytes exceeds '
                                 f'{HOOK_STATE_MAX}')
        return data

    def restore_state(self, data: bytes) -> None:
        """
        Restore the state `capture_state` produced (U280), all or
        nothing: everything is decoded and checked against the
        declarations first; then every hook gets a fresh state, holding
        the restored keys of a declared hook.  `HookStateError` (the
        state unchanged) for data that is not bytes, not JSON, has
        duplicate keys, other hook ids than the declared ones, an
        undeclared key or a value of another type, or for JSON that
        nests deeper than the format's two levels (checked without
        recursion before decoding: the load runs on a coroutine stack).
        """
        if not self._decl:
            raise HookStateError(f'{self.device}: no hook declares state')
        if type(data) is not bytes:     # pylint: disable=unidiomatic-typecheck
            raise HookStateError(f'{self.device}: the hook state is '
                                 f'{type(data).__name__}, not bytes')
        if len(data) > HOOK_STATE_MAX:
            raise HookStateError(f'{self.device}: the hook state of '
                                 f'{len(data)} bytes exceeds '
                                 f'{HOOK_STATE_MAX}')
        # {hook id: {key: scalar}}: two levels; deeper is never valid,
        # and is refused before json.loads could recurse into it
        if not _depth_ok(data, 2):
            raise HookStateError(f'{self.device}: the hook state nests '
                                 f'deeper than its two levels')
        try:
            doc = json.loads(data.decode('ascii'),
                             object_pairs_hook=_no_dup)
        except HookStateError as e:
            raise HookStateError(f'{self.device}: {e}') from None
        except (ValueError, RecursionError) as e:
            raise HookStateError(f'{self.device}: the hook state is not '
                                 f'valid: {type(e).__name__}: {e}') from None
        if not isinstance(doc, dict) or set(doc) != set(self._decl):
            raise HookStateError(
                f'{self.device}: the hook state is not of the declared hooks '
                f'{sorted(self._decl)}')
        new = {}
        for hid, decl in self._decl.items():
            enc = doc[hid]
            if not isinstance(enc, dict):
                raise HookStateError(f'{self.device}: hook {hid}: the state '
                                     f'is not an object')
            state = {}
            for key, value in enc.items():
                if key not in decl:
                    raise HookStateError(
                        f'{self.device}: hook {hid}: state key {key!r} is '
                        f'not declared')
                typ = decl[key]
                if typ is bytes:
                    if not isinstance(value, str):
                        raise HookStateError(
                            f'{self.device}: hook {hid}: state key {key!r} '
                            f'is not hex bytes')
                    try:
                        value = bytes.fromhex(value)
                    except ValueError:
                        raise HookStateError(
                            f'{self.device}: hook {hid}: state key {key!r} '
                            f'is not hex bytes') from None
                elif not _typed(value, typ):
                    raise HookStateError(
                        f'{self.device}: hook {hid}: state key {key!r} is '
                        f'{type(value).__name__}, declared '
                        f'{_STATE_TYPES[typ]}')
                state[key] = value
            new[hid] = state
        # checked: commit, a fresh state for every hook (as reset())
        for k in self._state:
            self._state[k] = new.get(k, {})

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
