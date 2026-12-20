# SPDX-License-Identifier: GPL-2.0-or-later
"""
pyqemu.overrides: overrides, hook validation and register hooks (U23).

The pure-Python layer of U23 over the machine IR of `pyqemu.ir`
(.agents/knowledge/patterns/machine-definition-schema.md sections 2.5,
4.3, 4.5; OC6-B, OC8, OC11; D3, D4, D18).  The module itself imports
only the standard library, `pyqemu.ir` and `pyqemu.peripheral`: no
extension and no ``pyqemu.board``/``pyqemu.qemu``.  Importing it still
runs the ``pyqemu`` package ``__init__``, which imports the pure-Python
``qemu.qmp``/``qemu.machine`` client modules (as for `pyqemu.ir`).
Importing it has no side effect; hook callables are imported only when
a `RegisterDispatcher` is built.  There is no module level mutable state
(D1, OC11): every result is a frozen `pyqemu.ir` value and every piece
of runtime state belongs to one dispatcher.

The generic C register block (``pyqemu-regblock``, ``qemu:U257``) takes
its masks from `register_masks`, the same rules as `RegisterDispatcher`;
`RegisterDispatcher` is the Python model of that contract and does not
run inside QEMU.  The C ``svd_stub`` runtime hook path (``qemu:U266``)
runs the same hooks through `pyqemu.regblock.RegisterHooks`, which
shares the hook call of the dispatcher (`_run_hook`).

Overrides
=========

``apply_overrides(machine, extra=(), *, mismatches=()) -> OverrideResult``
    Applies ``machine.overrides + extra`` in tuple order (last wins) to
    a working copy and returns the new frozen `MachineIR` (with
    ``overrides=()``: the applied overrides live in the report, so the
    result is not applied twice) and a `MergeReport`.  The input is not
    changed.

Targets (section 2.5): ``node`` (a ``DeviceNode.id``), a register as
``node.REG`` or ``node.registers.REG``, and a field as
``node.REG.FIELD`` or ``node.registers.REG.FIELD``.  ``REG`` is the
register's qualified name, its ``cluster_path`` and ``name`` joined with
dots (``CH[0].CFG``); a bare name is accepted when it is unique in the
block.  Every reading of the target is tried; one that matches no
element, or more than one, is `OverrideError`.  Report paths are
canonical: ``node``, ``node.registers.REG``, ``node.REG.FIELD``.

- ``replace``: ``value`` is an element of the target's type
  (`DeviceNode`, `Register`, `Field`).  It may rename the element
  (section 4.3) unless the new name exists.
- ``merge``: ``value`` is a mapping of attribute names to new values,
  restricted to the OC8 allowlist: a device's ``props`` and
  ``clock_in`` (mapping update), ``mmio`` (keyed by ``region``),
  ``irq_out``/``irq_in`` (keyed by ``name``); a register's ``access``,
  ``reset``, ``reset_mask`` and ``fields`` (keyed by ``name``); a
  field's ``access``.  An identity attribute (``id``, ``name``,
  ``cluster_path``, ``array_index``) or any other key is
  `OverrideError`.
- ``delete``: removes an existing element; a missing one is
  `OverrideError`.  It does not cascade: links and hooks that named the
  element are left for the validation pass to report.
- ``add``: ``value`` is a `DeviceNode` (target its id), a `Register`
  (``node.REG``), a `Field` (``node.REG.NAME``) or a `Hook` attached to
  a device (target the device id; the hook's own target must lie inside
  it).  An existing name is `OverrideError`.  A hook element cannot
  itself be replaced or deleted by an override in v0 (a device
  ``replace`` or ``delete`` still drops the device's hooks with it).

Every changed or added element gets the override's ``provenance``,
including the fields and MMIO mappings a merge brings in and every
nested element of an added device or register (MMIO mappings, register
block, registers, fields, hooks); the
`MergeEntry` keeps the prior element and its provenance and source
(that of the nearest enclosing element when the element records none,
as for SVD fields), so an imported (``svd``/``dts``/``alias``) value is
told apart from an override.  Nothing beyond the operation is validated
here: cross references, overlaps and field ranges are the validation
pass.

v0 limits (open for the user): only devices, registers and fields are
override targets.  Machine-level ``memory``, ``clocks``, ``buses``,
``controllers``, ``irq_links``, ``props``, ``firmware``, ``ports`` and
``hooks``, and a device's ``clock_out``, ``bus`` and ``bus_address``,
are not, although section 2.5 mentions IRQ, clock and
bus wiring and memory mappings and OC8 names "irq wiring"; the device's
``irq_out``/``irq_in`` are what merge covers.  Implementation selection
is a device ``replace``.

Mismatch source selection (OC8, section 4.3)
--------------------------------------------

An importer reports an irreconcilable DTS/SVD/alias disagreement as a
`SourceMismatch` (target, attribute, the candidate value per source).
It is resolved only by an override whose ``op`` is ``replace`` and
whose ``value`` is a `SourceSelection` naming ``source`` explicitly
(``dts``, ``svd``, ``alias`` or ``override``, the latter with its own
``value``).  A mismatch with no selection is `ImportMismatchError`,
even if another override touches the same target: "the override is
newer" is no tie-break.  Several selections for one mismatch are all
checked and recorded in the report in tuple order, the earlier ones
``superseded``; the last one wins.  A selection that matches no
mismatch, or names a source the mismatch does not have, is
`OverrideError`.  The chosen values are returned in
``MergeReport.selections`` for the importer to build the IR with;
selections do not edit the IR themselves.  `SourceMismatch` and
`SourceSelection` live here, not in `pyqemu.ir` (open for the user).

Hooks
=====

``validate_hooks(machine) -> tuple[HookBinding, ...]`` checks every
`Hook` of the machine and its devices (section 2.5, OC6-B) and returns
its resolved binding, or raises: a duplicate hook id is
`DuplicateNameError`; a target that does not resolve (or a device hook
that targets outside its device) is `UnknownReferenceError` (section
2.7; an override's own target stays `OverrideError`); every other bad
shape is `UnsupportedHookError` - unknown phase or mode, a callable
that is not ``module:function`` or ``module:Class.method``, a non-scalar
``config``, a bad ``provenance``, a machine-level runtime hook (machine
hooks are construction-time only, section 2.1), a runtime hook on a
device node that is not ``impl == "python"``, does not name a
`Peripheral` method (``read``, ``write``, ``reset``, ``realize``,
``unrealize``) of the device's ``python.class_ref`` class or uses
``merge``, and a runtime register/field hook on a block whose device is
not C (``qom`` or ``svd_stub``).  Construction hooks are validated but
never run by this module (running them is ``build(m)``, U24).

Register dispatch
-----------------

`RegisterDispatcher` models one device's register block with its
runtime register and field hooks.  It owns the register values and the
per-hook ``state`` dicts; two dispatchers over the same IR share
nothing.  Callables are imported when the dispatcher is built
(``resolver``, default `import_callable`).  ``reset()`` restores every
register to ``reset`` masked to its width, as QEMU's ``register_reset``
does, and gives every hook a fresh empty ``state``: hook state is model
state.  Open for the user: ``reset_mask`` is treated as validation
metadata and not applied; the alternative is ``reset & reset_mask``.

Default behaviour without a hook follows the QEMU Register API masks
(section 2.4; ``hw/core/register.c``): ``RO`` bits ignore writes,
``W1C`` bits clear on a written one, ``clear`` (clear-on-read) bits
clear after a read of their lane, and ``WO`` bits read as 0.  A
field's bits follow the field's own access and actions (the SVD
importer cascades them); the register's apply only to the bits no field
covers.  Any other access (``write_once``, ``rw_once``) or action is
not modelled: building the dispatcher raises `RegisterSchemaError`
(``at`` the register or field path) unless a ``replace`` hook covers
those bits - a register-level one the whole register, a field one its
field - or an override changes the rule.  An access must lie inside
one register; anything else is not a fault (D3): it reads 0, ignores
the write and returns a ``REG-UNCOVERED`` warning.  Registers may be
given in any order; overlapping ones are `RegisterConflictError`.
Open for the user: one non-native rule fails the whole block; the
alternative is a per-register diagnostic that leaves the rest usable.

On an access to a register the hooks run in this order, register hooks
before field hooks, and in declaration order within each:

1. ``before(ctx)`` - return ignored;
2. the default access, unless a register-level ``replace`` hook
   exists (a read side effect such as clear-on-read applies here);
3. ``replace(ctx) -> int`` - at most one per register or field.  A
   register hook returns the read value (``ctx.value`` is the stored
   value) or the value to store (``ctx.value`` is the written data); a
   field hook returns the field's bits (``ctx.value`` the field's
   stored or written bits), put into the result.  A write is committed
   after this step;
4. ``after(ctx) -> int | None`` - may replace the result (the read
   value, or the stored value of a write);
5. ``observe(ctx)`` - return ignored.

Register hooks see whole register values in ``ctx.value``, field hooks
the field's bits shifted down.  A ``replace``/``after`` result must be
an int (not a bool) in ``0 .. 2**width - 1`` of the register or field;
it is never truncated.  ``merge`` is a construction mode only.

The callback boundary is the one of `pyqemu.peripheral`: a callback
runs with the BQL and the GIL held on the thread making the access (in
this model: the caller's), must be short, touch only ``ctx.state`` and
pure Python helpers, and never call QEMU or the `pyqemu.board`
wrappers.  `BaseException` is caught at the boundary, and everything
done with it (including ``str()``) stays inside the guard: a
`PeripheralAccessError` keeps its MemTxResult (1..7); anything else,
and a bad ``replace``/``after`` result, is ``MEMTX_ERROR``.  The access
then returns an `AccessResult` with a `HookFailure` and never raises.
A failure after the commit of a write leaves the write committed;
likewise clear-on-read is committed in step 2, before field
``replace`` and the ``after``/``observe`` hooks run, so a failing hook
leaves the cleared bits cleared.  A
re-entrant access from inside a hook is refused with
``MEMTX_ACCESS_ERROR`` (as QEMU's re-entrancy guard).  A register with
no hook runs no Python callback.
"""

import dataclasses
import importlib
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from .ir import (
    Access, ClockRef, Diagnostic, DeviceNode, DuplicateNameError, Field,
    FrozenMap, FrozenValue, Hook, ImportMismatchError, IRQInput, IRQOutput,
    MachineIR, MMIOMapping, Override, OverrideError, Provenance, ReadAction,
    Register, RegisterBlock, RegisterConflictError, RegisterSchemaError,
    UnknownReferenceError, UnsupportedHookError, WriteAction,
)
from .peripheral import (
    MEMTX_ACCESS_ERROR, MEMTX_ERROR, MEMTX_OK, PeripheralAccessError,
)

__all__ = (
    'SourceSelection', 'SourceMismatch', 'Selection', 'MergeEntry',
    'MergeReport', 'OverrideResult', 'apply_overrides',
    'HookBinding', 'validate_hooks', 'import_callable',
    'HookContext', 'HookFailure', 'AccessResult', 'RegisterDispatcher',
    'RegisterMasks', 'register_masks', 'replace_keys',
)

_OPS = ('replace', 'merge', 'delete', 'add')
_SOURCES = ('dts', 'svd', 'alias', 'override')
_PHASES = ('construct', 'runtime')
_MODES = ('replace', 'merge', 'before', 'after', 'observe')
_RUNTIME_MODES = ('replace', 'before', 'after', 'observe')
_METHODS = ('read', 'write', 'reset', 'realize', 'unrealize')
_C_IMPLS = ('qom', 'svd_stub')
_REGS = 'registers.'

_MERGE_KEYS = FrozenMap({
    'device': frozenset({'props', 'clock_in', 'mmio', 'irq_out', 'irq_in'}),
    'register': frozenset({'access', 'reset', 'reset_mask', 'fields'}),
    'field': frozenset({'access'}),
})
_IDENTITY = FrozenMap({
    'device': frozenset({'id'}),
    'register': frozenset({'name', 'cluster_path', 'array_index'}),
    'field': frozenset({'name'}),
})
_CALLABLE = re.compile(r'[A-Za-z_]\w*(\.[A-Za-z_]\w*)*'
                       r':[A-Za-z_]\w*(\.[A-Za-z_]\w*)?$')


# Value types

@dataclass(frozen=True)
class SourceSelection(FrozenValue):
    """
    The ``value`` of an override that resolves a `SourceMismatch`.

    ``source`` names the winning source; ``value`` is required for, and
    only allowed with, ``source="override"``.
    """

    attribute: str
    source: Literal['dts', 'svd', 'alias', 'override']
    value: Any = None

    def __post_init__(self) -> None:
        super().__post_init__()
        if self.source not in _SOURCES:
            raise OverrideError(f'source selection needs an explicit source '
                                f'{_SOURCES}, got {self.source!r}')
        if (self.value is not None) != (self.source == 'override'):
            raise OverrideError('a source selection carries a value only '
                                'for source="override"')
        object.__setattr__(self, 'value', _freeze_value(self.value))


@dataclass(frozen=True)
class SourceMismatch(FrozenValue):
    """
    An importer's irreconcilable disagreement on ``target``.``attribute``.

    ``candidates`` maps ``dts``/``svd``/``alias`` to that source's value.
    """

    target: str
    attribute: str
    candidates: Mapping[str, Any]
    at: str | None = None

    def __post_init__(self) -> None:
        super().__post_init__()
        bad = [k for k in self.candidates if k not in _SOURCES[:3]]
        if bad or len(self.candidates) < 2:
            raise ImportMismatchError(
                f'a mismatch needs two or more candidates among '
                f'{_SOURCES[:3]}, got {sorted(self.candidates)}', at=self.at)


@dataclass(frozen=True)
class Selection(FrozenValue):
    """A resolved `SourceMismatch`: the chosen source and value."""

    mismatch: SourceMismatch
    source: str
    value: Any
    override: Override


@dataclass(frozen=True)
class MergeEntry(FrozenValue):
    """
    One applied override.

    ``index`` is its position in the applied tuple; ``path`` the
    canonical path of the element; ``kind`` ``device``, ``register``,
    ``field``, ``hook`` or ``selection``.  ``prior`` is the element
    before the operation (None for ``add``), ``prior_source`` and
    ``prior_provenance`` its provenance (None when it had none);
    the provenance falls back to the nearest enclosing element's when
    the element records none (an imported field); ``result`` the
    element after it (None for ``delete``).  ``keys``
    are the merged attributes.  ``superseded`` is True when a later
    entry changed the same path (last wins).
    """

    index: int
    target: str
    path: str
    op: str
    kind: str
    prior: Any
    prior_source: str | None
    prior_provenance: Provenance | None
    result: Any
    keys: tuple[str, ...]
    reason: str
    provenance: Provenance
    superseded: bool = False


@dataclass(frozen=True)
class MergeReport(FrozenValue):
    """The merge report of `apply_overrides` (section 4.3)."""

    entries: tuple[MergeEntry, ...] = ()
    selections: tuple[Selection, ...] = ()

    def for_path(self, path: str) -> tuple[MergeEntry, ...]:
        """The entries that touched ``path``, in order."""
        return tuple(e for e in self.entries if e.path == path)


@dataclass(frozen=True)
class OverrideResult(FrozenValue):
    """The overridden machine and its merge report."""

    machine: MachineIR
    report: MergeReport


def _freeze_value(value: Any) -> Any:
    return FrozenMap({'v': value})['v']


# Target resolution

@dataclass(frozen=True)
class _Loc:
    kind: str
    dev: int
    reg: int | None = None
    fld: int | None = None


def _qname(reg: Register) -> str:
    return '.'.join(reg.cluster_path + (reg.name,))


def _match_regs(regs: tuple, name: str) -> list:
    exact = [j for j, r in enumerate(regs) if _qname(r) == name]
    if exact or '.' in name:
        return exact
    return [j for j, r in enumerate(regs) if r.name == name]


def _reg_paths(rest: str) -> list:
    """``rest`` as a register path, with and without ``registers.``."""
    out = [rest]
    if rest.startswith(_REGS):
        out.append(rest[len(_REGS):])
    return out


def _locate(devices: list, target: str) -> list:
    """Every element ``target`` names, as `_Loc`s (no duplicates)."""
    found = []
    for i, dev in enumerate(devices):
        if target == dev.id:
            found.append(_Loc('device', i))
            continue
        if not target.startswith(dev.id + '.') or dev.registers is None:
            continue
        regs = dev.registers.registers
        rest = target[len(dev.id) + 1:]
        for rp in _reg_paths(rest):
            found += [_Loc('register', i, j) for j in _match_regs(regs, rp)]
        if '.' in rest:
            rpath, fname = rest.rsplit('.', 1)
            for rp in _reg_paths(rpath):
                for j in _match_regs(regs, rp):
                    found += [_Loc('field', i, j, k)
                              for k, f in enumerate(regs[j].fields)
                              if f.name == fname]
    return list(dict.fromkeys(found))


def _resolve(devices: list, target: str, at: str,
             err: type = OverrideError) -> _Loc:
    """
    The one element ``target`` names; ``err`` (`OverrideError` for an
    override target, `UnknownReferenceError` for a hook reference) when
    it names none or several.
    """
    locs = _locate(devices, target)
    if not locs:
        raise err(f'target {target!r} does not resolve', at=at)
    if len(locs) > 1:
        raise err(f'target {target!r} is ambiguous: '
                  f'{[_path(devices, x) for x in locs]}', at=at)
    return locs[0]


def _path(devices: list, loc: _Loc) -> str:
    dev = devices[loc.dev]
    if loc.kind == 'device':
        return dev.id
    reg = dev.registers.registers[loc.reg]
    if loc.kind == 'register':
        return f'{dev.id}.{_REGS}{_qname(reg)}'
    return f'{dev.id}.{_qname(reg)}.{reg.fields[loc.fld].name}'


def _renamed(devices: list, loc: _Loc, new: Any) -> str:
    """The canonical path of ``new`` once stored at ``loc``."""
    dev = devices[loc.dev]
    if loc.kind == 'device':
        return new.id
    if loc.kind == 'register':
        return f'{dev.id}.{_REGS}{_qname(new)}'
    reg = dev.registers.registers[loc.reg]
    return f'{dev.id}.{_qname(reg)}.{new.name}'


def _origin(devices: list, loc: _Loc) -> Provenance | None:
    """
    The provenance of the element at ``loc``: its own, else that of the
    nearest enclosing register, block or device that records one (the
    SVD importer records none on fields).
    """
    dev = devices[loc.dev]
    chain = [dev]
    if loc.kind != 'device':
        reg = dev.registers.registers[loc.reg]
        chain[:0] = [reg, dev.registers]
        if loc.kind == 'field':
            chain.insert(0, reg.fields[loc.fld])
    return next((e.provenance for e in chain if e.provenance is not None),
                None)


def _element(devices: list, loc: _Loc) -> Any:
    dev = devices[loc.dev]
    if loc.kind == 'device':
        return dev
    reg = dev.registers.registers[loc.reg]
    return reg if loc.kind == 'register' else reg.fields[loc.fld]


def _store(devices: list, loc: _Loc, new: Any) -> None:
    """Put ``new`` at ``loc`` (None deletes) in the working list."""
    if loc.kind == 'device':
        if new is None:
            del devices[loc.dev]
        else:
            devices[loc.dev] = new
        return
    dev = devices[loc.dev]
    regs = list(dev.registers.registers)
    if loc.kind == 'register':
        if new is None:
            del regs[loc.reg]
        else:
            regs[loc.reg] = new
    else:
        fields = list(regs[loc.reg].fields)
        if new is None:
            del fields[loc.fld]
        else:
            fields[loc.fld] = new
        regs[loc.reg] = dataclasses.replace(regs[loc.reg],
                                            fields=tuple(fields))
    _set_regs(devices, loc.dev, regs)


def _set_regs(devices: list, i: int, regs: list) -> None:
    dev = devices[i]
    regs = sorted(regs, key=lambda r: r.offset)
    devices[i] = dataclasses.replace(
        dev, registers=dataclasses.replace(dev.registers,
                                           registers=tuple(regs)))


# Overrides

def _check_override(o: Any, at: str) -> None:
    if not isinstance(o, Override):
        raise OverrideError(f'not an Override: {type(o).__name__}', at=at)
    if o.op not in _OPS:
        raise OverrideError(f'unknown override op {o.op!r}', at=at)
    if not isinstance(o.target, str) or not o.target:
        raise OverrideError('override target must be a non-empty string',
                            at=at)
    if not isinstance(o.reason, str) or not o.reason.strip():
        raise OverrideError('override needs a reason', at=at)
    if not isinstance(o.provenance, Provenance):
        raise OverrideError('override needs a Provenance', at=at)


def _type_of(kind: str) -> type:
    return {'device': DeviceNode, 'register': Register, 'field': Field}[kind]


def _name_of(kind: str, elem: Any) -> str:
    if kind == 'device':
        return elem.id
    return _qname(elem) if kind == 'register' else elem.name


def _siblings(devices: list, loc: _Loc) -> list:
    """The elements sharing ``loc``'s namespace, ``loc`` excluded."""
    if loc.kind == 'device':
        return [d for i, d in enumerate(devices) if i != loc.dev]
    regs = devices[loc.dev].registers.registers
    if loc.kind == 'register':
        return [r for j, r in enumerate(regs) if j != loc.reg]
    return [f for k, f in enumerate(regs[loc.reg].fields) if k != loc.fld]


def _keyed(old: tuple, new: Any, key: str, typ: type, what: str,
           at: str, prov: Provenance) -> tuple:
    """
    Merge a tuple of ``typ`` keyed by attribute ``key``; a merged item
    that has a ``provenance`` field gets ``prov``.
    """
    if not isinstance(new, tuple) or \
            not all(isinstance(v, typ) for v in new):
        raise OverrideError(f'merge of {what}: expected a tuple of '
                            f'{typ.__name__}', at=at)
    out = list(old)
    for v in new:
        if 'provenance' in (f.name for f in dataclasses.fields(v)):
            v = dataclasses.replace(v, provenance=prov)
        for n, cur in enumerate(out):
            if getattr(cur, key) == getattr(v, key):
                out[n] = v
                break
        else:
            out.append(v)
    return tuple(out)


def _mapping(old: Mapping, new: Any, check: Callable, what: str,
             at: str) -> FrozenMap:
    if not isinstance(new, Mapping) or \
            not all(isinstance(k, str) and check(v) for k, v in new.items()):
        raise OverrideError(f'merge of {what}: bad mapping value', at=at)
    return FrozenMap({**old, **new})


def _is_scalar(v: Any) -> bool:
    return isinstance(v, (int, bool, str))


def _is_uint(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= 0


def _merge(kind: str, elem: Any, value: Any, at: str,
           prov: Provenance) -> tuple:
    if not isinstance(value, Mapping) or not value:
        raise OverrideError('merge needs a non-empty mapping of attributes',
                            at=at)
    keys = tuple(value)
    for k in keys:
        if k in _IDENTITY[kind]:
            raise OverrideError(f'merge cannot change identity {k!r} of a '
                                f'{kind}: use replace or delete+add', at=at)
        if k not in _MERGE_KEYS[kind]:
            raise OverrideError(f'{k!r} is not mergeable on a {kind} '
                                f'(allowed: {sorted(_MERGE_KEYS[kind])})',
                                at=at)
    changes = {}
    for k, v in value.items():
        old = getattr(elem, k)
        if k == 'props':
            changes[k] = _mapping(old, v, _is_scalar, k, at)
        elif k == 'clock_in':
            changes[k] = _mapping(old, v, lambda x: isinstance(x, ClockRef),
                                  k, at)
        elif k == 'mmio':
            changes[k] = _keyed(old, v, 'region', MMIOMapping, k, at, prov)
        elif k == 'irq_out':
            changes[k] = _keyed(old, v, 'name', IRQOutput, k, at, prov)
        elif k == 'irq_in':
            changes[k] = _keyed(old, v, 'name', IRQInput, k, at, prov)
        elif k == 'fields':
            merged = _keyed(old, v, 'name', Field, k, at, prov)
            changes[k] = tuple(sorted(merged, key=lambda f: f.lsb))
        elif k == 'access':
            if not isinstance(v, Access):
                try:
                    v = Access(v)
                except ValueError:
                    raise OverrideError(f'merge of access: bad value {v!r}',
                                        at=at) from None
            changes[k] = v
        else:
            if not _is_uint(v):
                raise OverrideError(f'merge of {k}: expected an unsigned '
                                    f'int, got {v!r}', at=at)
            changes[k] = v
    return dataclasses.replace(elem, **changes), keys


def _all_hook_ids(machine_hooks: tuple, devices: list) -> set:
    ids = {h.id for h in machine_hooks}
    for d in devices:
        ids.update(h.id for h in d.hooks)
    return ids


def _stamp(elem: Any, prov: Provenance) -> Any:
    """
    ``elem`` with ``prov`` as its provenance and that of every nested IR
    element that records one: a device's MMIO mappings, register block,
    registers, fields and hooks; a block's registers; a register's
    fields.
    """
    changes = {'provenance': prov}
    if isinstance(elem, DeviceNode):
        changes['mmio'] = tuple(_stamp(m, prov) for m in elem.mmio)
        changes['hooks'] = tuple(_stamp(h, prov) for h in elem.hooks)
        if elem.registers is not None:
            changes['registers'] = _stamp(elem.registers, prov)
    elif isinstance(elem, RegisterBlock):
        changes['registers'] = tuple(_stamp(r, prov)
                                     for r in elem.registers)
    elif isinstance(elem, Register):
        changes['fields'] = tuple(_stamp(f, prov) for f in elem.fields)
    return dataclasses.replace(elem, **changes)


def _add(devices: list, machine_hooks: tuple, o: Override,
         at: str) -> tuple:
    """Apply an ``add``; returns (kind, path, result)."""
    v, t = o.value, o.target
    if isinstance(v, DeviceNode):
        if t != v.id:
            raise OverrideError(f'add of device {v.id!r} must target its id',
                                at=at)
        if any(d.id == t for d in devices):
            raise OverrideError(f'device {t!r} already exists', at=at)
        new = _stamp(v, o.provenance)
        devices.append(new)
        return 'device', t, new
    if isinstance(v, Hook):
        locs = [x for x in _locate(devices, t) if x.kind == 'device']
        if len(locs) != 1:
            raise OverrideError(f'hook add must target one device, got '
                                f'{t!r}', at=at)
        dev = devices[locs[0].dev]
        if v.target != dev.id and not v.target.startswith(dev.id + '.'):
            raise OverrideError(f'hook {v.id!r} targets {v.target!r}, '
                                f'outside device {dev.id!r}', at=at)
        if v.id in _all_hook_ids(machine_hooks, devices):
            raise OverrideError(f'hook {v.id!r} already exists', at=at)
        new = dataclasses.replace(v, provenance=o.provenance)
        devices[locs[0].dev] = dataclasses.replace(dev,
                                                   hooks=dev.hooks + (new,))
        return 'hook', f'{dev.id}#{v.id}', new
    if isinstance(v, Register):
        qn = _qname(v)
        owners = [i for i, d in enumerate(devices)
                  if t in (f'{d.id}.{_REGS}{qn}', f'{d.id}.{qn}')]
        if len(owners) != 1:
            raise OverrideError(f'add of register {qn!r} must target '
                                f'node.registers.{qn} or node.{qn}, got '
                                f'{t!r}', at=at)
        i = owners[0]
        if devices[i].registers is None:
            raise OverrideError(f'device {devices[i].id!r} has no register '
                                'block', at=at)
        regs = list(devices[i].registers.registers)
        if any(_qname(r) == qn for r in regs):
            raise OverrideError(f'register {qn!r} already exists', at=at)
        new = _stamp(v, o.provenance)
        regs.append(new)
        _set_regs(devices, i, regs)
        return 'register', f'{devices[i].id}.{_REGS}{qn}', new
    if isinstance(v, Field):
        if not t.endswith('.' + v.name):
            raise OverrideError(f'add of field {v.name!r} must target '
                                f'node.REG.{v.name}, got {t!r}', at=at)
        parent = t[:-len(v.name) - 1]
        rlocs = []
        for i, d in enumerate(devices):
            if d.registers is None or not parent.startswith(d.id + '.'):
                continue
            rp = parent[len(d.id) + 1:]
            rps = {rp, rp[len(_REGS):]} if rp.startswith(_REGS) else {rp}
            for name in rps:
                rlocs += [_Loc('register', i, j)
                          for j in _match_regs(d.registers.registers, name)]
        rlocs = list(dict.fromkeys(rlocs))
        if len(rlocs) != 1:
            raise OverrideError(f'field add target {t!r}: the register does '
                                'not resolve to exactly one register', at=at)
        loc = rlocs[0]
        regs = list(devices[loc.dev].registers.registers)
        reg = regs[loc.reg]
        if any(f.name == v.name for f in reg.fields):
            raise OverrideError(f'field {v.name!r} already exists', at=at)
        new = dataclasses.replace(v, provenance=o.provenance)
        regs[loc.reg] = dataclasses.replace(reg, fields=tuple(sorted(
            reg.fields + (new,), key=lambda f: f.lsb)))
        _set_regs(devices, loc.dev, regs)
        dev = devices[loc.dev]
        return 'field', f'{dev.id}.{_qname(reg)}.{v.name}', new
    raise OverrideError(f'add needs a DeviceNode, Register, Field or Hook, '
                        f'got {type(v).__name__}', at=at)


def _apply_one(devices: list, machine_hooks: tuple, o: Override,
               index: int, at: str) -> MergeEntry:
    keys = ()
    if o.op == 'add':
        kind, path, result = _add(devices, machine_hooks, o, at)
        prior = prov = None
    else:
        loc = _resolve(devices, o.target, at)
        kind, path = loc.kind, _path(devices, loc)
        prior = _element(devices, loc)
        prov = _origin(devices, loc)
        if o.op == 'delete':
            if o.value is not None:
                raise OverrideError('delete takes no value', at=at)
            result = None
        elif o.op == 'replace':
            typ = _type_of(kind)
            if not isinstance(o.value, typ):
                raise OverrideError(f'replace of a {kind} needs a '
                                    f'{typ.__name__}, got '
                                    f'{type(o.value).__name__}', at=at)
            name = _name_of(kind, o.value)
            if name != _name_of(kind, prior) and any(
                    _name_of(kind, s) == name
                    for s in _siblings(devices, loc)):
                raise OverrideError(f'replace renames to existing {kind} '
                                    f'{name!r}', at=at)
            result = dataclasses.replace(o.value, provenance=o.provenance)
        else:
            result, keys = _merge(kind, prior, o.value, at, o.provenance)
            result = dataclasses.replace(result, provenance=o.provenance)
        if result is not None and o.op == 'replace':
            path = _renamed(devices, loc, result)
        _store(devices, loc, result)
    return MergeEntry(index=index, target=o.target, path=path, op=o.op,
                      kind=kind, prior=prior,
                      prior_source=prov.source if prov else None,
                      prior_provenance=prov, result=result, keys=keys,
                      reason=o.reason, provenance=o.provenance)


def _select(mismatches: tuple, selections: list) -> tuple:
    """
    Resolve each mismatch by its explicit selections, in tuple order.

    Returns ``(every, winners)``: every selection override as
    ``(index, Selection)`` (each one validated and recorded) and, per
    mismatch, the last one, which wins.
    """
    every, winners, used, seen = [], [], set(), set()
    for m in mismatches:
        if not isinstance(m, SourceMismatch):
            raise TypeError(f'not a SourceMismatch: {type(m).__name__}')
        if (m.target, m.attribute) in seen:
            raise ImportMismatchError(f'{m.target}.{m.attribute}: reported '
                                      'twice', at=m.at)
        seen.add((m.target, m.attribute))
        hits = [(n, o, at) for n, o, at in selections
                if o.target == m.target and o.value.attribute == m.attribute]
        if not hits:
            raise ImportMismatchError(
                f'{m.target}.{m.attribute}: sources '
                f'{sorted(m.candidates)} disagree and no override selects '
                'a source explicitly (source="dts"|"svd"|"alias"|'
                '"override"); an override is no implicit tie-break',
                at=m.at)
        for n, o, at in hits:
            used.add(n)
            sel = o.value
            if sel.source == 'override':
                value = sel.value
            elif sel.source in m.candidates:
                value = m.candidates[sel.source]
            else:
                raise OverrideError(f'{m.target}.{m.attribute}: selected '
                                    f'source {sel.source!r} is not among '
                                    f'{sorted(m.candidates)}', at=at)
            every.append((n, Selection(m, sel.source, value, o)))
        winners.append(every[-1][1])
    for n, o, at in selections:
        if n not in used:
            raise OverrideError(f'source selection for {o.target}.'
                                f'{o.value.attribute} matches no mismatch',
                                at=at)
    return every, winners


def apply_overrides(machine: MachineIR, extra: tuple = (), *,
                    mismatches: tuple = ()) -> OverrideResult:
    """
    Apply ``machine.overrides + extra`` in order; see the module doc.

    ``mismatches`` are the importer's `SourceMismatch`es; each must be
    resolved by an explicit `SourceSelection` override, else
    `ImportMismatchError`.  Raises `OverrideError` on the first bad
    override; ``machine`` is never changed.
    """
    if not isinstance(machine, MachineIR):
        raise TypeError(f'not a MachineIR: {type(machine).__name__}')
    overrides = tuple(machine.overrides) + tuple(extra)
    devices = list(machine.devices)
    plain, selections = [], []
    for n, o in enumerate(overrides):
        prov = getattr(getattr(o, 'provenance', None), 'location', '?')
        at = f'overrides[{n}] ({prov})'
        _check_override(o, at)
        if isinstance(o.value, SourceSelection):
            if o.op != 'replace':
                raise OverrideError('a source selection is a replace', at=at)
            selections.append((n, o, at))
        else:
            plain.append((n, o, at))
    every, winners = _select(tuple(mismatches), selections)
    entries = {}
    for n, sel in every:
        o = sel.override
        entries[n] = MergeEntry(
            index=n, target=o.target,
            path=f'{o.target}#{sel.mismatch.attribute}', op=o.op,
            kind='selection', prior=sel.mismatch.candidates,
            prior_source=None, prior_provenance=None, result=sel.value,
            keys=(sel.mismatch.attribute,), reason=o.reason,
            provenance=o.provenance)
    for n, o, at in plain:
        entries[n] = _apply_one(devices, machine.hooks, o, n, at)
    ordered = [entries[n] for n in sorted(entries)]
    final = []
    for i, e in enumerate(ordered):
        later = any(x.path == e.path for x in ordered[i + 1:])
        final.append(dataclasses.replace(e, superseded=later))
    out = dataclasses.replace(machine, devices=tuple(devices), overrides=())
    return OverrideResult(out, MergeReport(
        tuple(final), tuple(winners)))


# Hooks

@dataclass(frozen=True)
class HookBinding(FrozenValue):
    """
    A validated hook and what it resolves to.

    ``owner`` is the device that declares it (None for a machine hook);
    ``device`` the target's device; ``kind`` ``device``, ``register`` or
    ``field``; ``path`` the canonical target path; ``register`` the
    qualified register name and ``field`` the field name, when
    applicable; ``method`` the `Peripheral` method of a runtime device
    hook.
    """

    hook: Hook
    owner: str | None
    device: str
    kind: str
    path: str
    register: str | None = None
    field: str | None = None
    method: str | None = None


def _bind(devices: list, hook: Any, owner: DeviceNode | None) -> HookBinding:
    at = f'{owner.id + "." if owner else ""}hooks[{getattr(hook, "id", "?")}]'
    if not isinstance(hook, Hook):
        raise UnsupportedHookError(f'not a Hook: {type(hook).__name__}', at=at)
    if not isinstance(hook.id, str) or not hook.id:
        raise UnsupportedHookError('hook id must be a non-empty string', at=at)
    if hook.phase not in _PHASES:
        raise UnsupportedHookError(f'unknown hook phase {hook.phase!r}', at=at)
    if hook.mode not in _MODES:
        raise UnsupportedHookError(f'unknown hook mode {hook.mode!r}', at=at)
    if not isinstance(hook.callable, str) or \
            not _CALLABLE.match(hook.callable):
        raise UnsupportedHookError(
            f'hook callable {hook.callable!r} is not "module:function" or '
            '"module:Class.method"', at=at)
    for k, v in hook.config.items():
        if not isinstance(k, str) or not _is_scalar(v):
            raise UnsupportedHookError(f'hook config {k!r} is not a scalar '
                                       '(int, bool or str)', at=at)
    if hook.provenance is not None and \
            not isinstance(hook.provenance, Provenance):
        raise UnsupportedHookError('hook provenance must be a Provenance',
                                   at=at)
    if not isinstance(hook.target, str):
        raise UnsupportedHookError('hook target must be a string', at=at)
    if owner is None and hook.phase == 'runtime':
        raise UnsupportedHookError(
            'a machine-level hook is construction-time only (section 2.1); '
            'attach a runtime hook to its device', at=at)
    loc = _resolve(devices, hook.target, at, UnknownReferenceError)
    dev = devices[loc.dev]
    if owner is not None and dev.id != owner.id:
        raise UnknownReferenceError(f'hook target {hook.target!r} is outside '
                                    f'its device {owner.id!r}', at=at)
    reg = fld = method = None
    if loc.kind != 'device':
        r = dev.registers.registers[loc.reg]
        reg = _qname(r)
        if loc.kind == 'field':
            fld = r.fields[loc.fld].name
    if hook.phase == 'runtime':
        if hook.mode not in _RUNTIME_MODES:
            raise UnsupportedHookError(f'runtime hook mode {hook.mode!r}: '
                                       f'use one of {_RUNTIME_MODES}', at=at)
        if loc.kind == 'device':
            if dev.impl != 'python':
                raise UnsupportedHookError(
                    f'runtime device hook on {dev.id!r} (impl '
                    f'{dev.impl!r}) needs impl="python"', at=at)
            mod, qual = hook.callable.split(':', 1)
            qual = qual.split('.')
            if len(qual) != 2 or qual[1] not in _METHODS:
                raise UnsupportedHookError(
                    'a runtime device hook names a Peripheral method '
                    f'"module:Class.{{{",".join(_METHODS)}}}"', at=at)
            cls = f'{mod}:{qual[0]}'
            if dev.python is None or dev.python.class_ref != cls:
                raise UnsupportedHookError(
                    f'runtime device hook class {cls!r} is not the '
                    f'device\'s Python class '
                    f'{getattr(dev.python, "class_ref", None)!r}', at=at)
            method = qual[1]
        elif dev.impl not in _C_IMPLS:
            raise UnsupportedHookError(
                f'runtime register/field hook on {dev.id!r} (impl '
                f'{dev.impl!r}) needs a C block (impl "qom" or "svd_stub", '
                'OC6-B); a Python peripheral implements it in its methods',
                at=at)
    return HookBinding(hook, owner.id if owner else None, dev.id, loc.kind,
                       _path(devices, loc), reg, fld, method)


def validate_hooks(machine: MachineIR) -> tuple[HookBinding, ...]:
    """Validate every hook of ``machine``; see the module docstring."""
    devices = list(machine.devices)
    out, seen = [], set()
    pairs = [(h, None) for h in machine.hooks]
    pairs += [(h, d) for d in devices for h in d.hooks]
    for hook, owner in pairs:
        b = _bind(devices, hook, owner)
        if b.hook.id in seen:
            raise DuplicateNameError(f'duplicate hook id {b.hook.id!r}',
                                     at=b.path)
        seen.add(b.hook.id)
        out.append(b)
    return tuple(out)


def import_callable(path: str) -> Callable:
    """
    Import ``"module:function"`` or ``"module:Class.method"``.

    Any failure, or a non-callable result, is `UnsupportedHookError`.
    """
    if not isinstance(path, str) or not _CALLABLE.match(path):
        raise UnsupportedHookError(f'bad callable path {path!r}')
    mod, qual = path.split(':', 1)
    try:
        obj = importlib.import_module(mod)
        for part in qual.split('.'):
            obj = getattr(obj, part)
    except Exception as e:   # pylint: disable=broad-except
        raise UnsupportedHookError(f'cannot import {path!r}: {e}') from e
    if not callable(obj):
        raise UnsupportedHookError(f'{path!r} is not callable')
    return obj


# Register dispatch

@dataclass(frozen=True)
class HookFailure:
    """Why a hook failed an access: no exception object is kept."""

    hook_id: str
    mode: str
    error: str
    message: str


@dataclass(frozen=True)
class AccessResult:
    """
    The outcome of a dispatched access; never an exception.

    ``value`` is the read value (0 for a write or a failed access);
    ``result`` a MemTxResult; ``failure`` the failing hook;
    ``diagnostic`` a warning such as ``REG-UNCOVERED`` (D3).
    """

    value: int
    result: int = MEMTX_OK
    failure: HookFailure | None = None
    diagnostic: Diagnostic | None = None


class HookContext:
    """
    What a register/field hook sees.

    ``value`` is the current value (whole register or field bits) and
    the only attribute the hook's return value replaces; ``stored`` the
    register's stored value before the access; ``state`` the hook's own
    dict, private to this hook and this dispatcher.
    """

    __slots__ = ('hook_id', 'config', 'device', 'register', 'field',
                 'offset', 'size', 'is_write', 'value', 'stored', 'state')

    def __init__(self, **kw: Any):
        for k in self.__slots__:
            setattr(self, k, kw[k])


_NATIVE_WRITE = frozenset({WriteAction.MODIFY, WriteAction.W1C})
_NATIVE_READ = frozenset({ReadAction.READ, ReadAction.CLEAR})
_NATIVE_ACCESS = frozenset({Access.RO, Access.WO, Access.RW})


def _mask(width: int, lsb: int = 0) -> int:
    return ((1 << width) - 1) << lsb


class _Reg:
    """
    Per-dispatcher view of one register: masks and bound hooks.

    Each field's bits follow the field's own (cascaded) access and
    actions; the register's apply only to the bits no field covers.
    ``replaced`` holds the field names with a ``replace`` hook, and
    None for a register-level one: such bits do not use the default
    path, so a non-native rule on them is allowed.
    """

    __slots__ = ('reg', 'path', 'nbytes', 'wmask', 'ro', 'wo', 'w1c',
                 'cor', 'hooks')

    def __init__(self, reg: Register, device: str, replaced: frozenset):
        qn = _qname(reg)
        self.reg = reg
        self.path = f'{device}.{_REGS}{qn}'
        self.nbytes = reg.width // 8
        self.wmask = _mask(reg.width)
        covered = 0
        units = []
        for f in reg.fields:
            m = _mask(f.width, f.lsb) & self.wmask
            covered |= m
            units.append((f, m, f'{device}.{qn}.{f.name}'))
        if self.wmask & ~covered:
            units.append((reg, self.wmask & ~covered, self.path))
        self.ro = self.wo = self.w1c = self.cor = 0
        for el, m, at in units:
            if None in replaced or (el is not reg and el.name in replaced):
                continue
            if el.access not in _NATIVE_ACCESS:
                raise RegisterSchemaError(
                    f'{at}: access {el.access.value} needs a replace hook '
                    'or an override (no Register API mask)', at=at)
            if el.on_write not in _NATIVE_WRITE:
                raise RegisterSchemaError(
                    f'{at}: write action {el.on_write.value} needs a '
                    'replace hook or an override', at=at)
            if el.on_read not in _NATIVE_READ:
                raise RegisterSchemaError(
                    f'{at}: read action {el.on_read.value} needs a replace '
                    'hook or an override', at=at)
            self.ro |= m if el.access == Access.RO else 0
            self.wo |= m if el.access == Access.WO else 0
            self.w1c |= m if el.on_write == WriteAction.W1C else 0
            self.cor |= m if el.on_read == ReadAction.CLEAR else 0
        self.hooks = None


def _block_regs(blk: RegisterBlock, device: str,
                replaced: frozenset = frozenset()) -> list:
    """
    The `_Reg` views of ``blk``'s registers, sorted by offset: overlap
    is `RegisterConflictError`, a non-native rule not covered by a
    ``replace`` hook (``replaced``: (register, field) keys) is
    `RegisterSchemaError`.  The one rule set of `RegisterDispatcher`
    and `register_masks` (the C register block, U257).
    """
    regs = []
    end, prev = -1, None
    for r in sorted(blk.registers, key=lambda r: r.offset):
        if r.offset < end:
            raise RegisterConflictError(
                f'{device}: register {_qname(r)} overlaps '
                f'{_qname(prev)}', at=f'{device}.{_REGS}{_qname(r)}')
        end, prev = r.offset + r.width // 8, r
        qn = _qname(r)
        names = frozenset(f for (rn, f) in replaced if rn == qn)
        regs.append(_Reg(r, device, names))
    return regs


@dataclass(frozen=True)
class RegisterMasks(FrozenValue):
    """
    The Register API view of one register without hooks (U257): what
    the generic C register block gets for it.

    ``name`` is the qualified name, ``path`` the canonical register
    path; ``reset`` is ``reset`` masked to ``width`` (``reset_mask`` is
    not applied, as in `RegisterDispatcher.reset`); ``ro``, ``wo``,
    ``w1c`` and ``cor`` are the bit masks of `RegisterDispatcher`'s
    default access.
    """

    name: str
    path: str
    offset: int
    width: int
    reset: int
    ro: int
    wo: int
    w1c: int
    cor: int


def register_masks(block: RegisterBlock, device: str | None = None, *,
                   replaced: frozenset = frozenset()
                   ) -> tuple[RegisterMasks, ...]:
    """
    The `RegisterMasks` of every register of ``block`` (``device``
    defaults to ``block.peripheral``), sorted by offset, by the rules of
    `RegisterDispatcher`: `RegisterConflictError` for an overlap and
    `RegisterSchemaError` for an access or action that has no Register
    API mask (the whole block fails, as for the dispatcher).
    ``replaced`` holds the (register, field) keys of the ``replace``
    hooks (`replace_keys`, U266): their bits get no mask and may carry a
    non-native rule, as in the dispatcher; empty without hooks.
    """
    if not isinstance(block, RegisterBlock):
        raise TypeError('block must be a pyqemu.ir.RegisterBlock')
    dev = block.peripheral if device is None else device
    return tuple(RegisterMasks(_qname(x.reg), x.path, x.reg.offset,
                               x.reg.width, x.reg.reset & x.wmask, x.ro,
                               x.wo, x.w1c, x.cor)
                 for x in _block_regs(block, dev, replaced))


def _failure(hook: Hook, exc: BaseException) -> tuple:
    """(MemTxResult, HookFailure) for ``exc``; never raises."""
    try:
        result = MEMTX_ERROR
        if isinstance(exc, PeripheralAccessError):
            r = getattr(exc, 'result', None)
            if isinstance(r, int) and not isinstance(r, bool) and \
                    1 <= r <= 7:
                result = r
        name = type(exc).__name__
        try:
            message = str(exc)
        except BaseException:   # pylint: disable=broad-except
            message = f'<unprintable {name}>'
        return result, HookFailure(hook.id, hook.mode, name, message)
    except BaseException:   # pylint: disable=broad-except
        return MEMTX_ERROR, HookFailure('?', '?', '?', '<unprintable>')


def _run_hook(device: str, states: dict, hook: Hook, fld: Field | None,
              fn: Callable, reg: Register, offset: int, size: int,
              write: bool, value: int, old: int) -> tuple:
    """
    Run one register/field hook with its `HookContext` (``states`` maps
    hook ids to their state dicts); returns (True, the checked result
    or None) or (False, (MemTxResult, `HookFailure`)) and never raises.
    The one hook call of `RegisterDispatcher` and of the C register
    block's `pyqemu.regblock.RegisterHooks` (U266).
    """
    try:
        if fld is not None:
            value = (value >> fld.lsb) & _mask(fld.width)
        ctx = HookContext(hook_id=hook.id, config=hook.config,
                          device=device, register=reg, field=fld,
                          offset=offset, size=size, is_write=write,
                          value=value, stored=old, state=states[hook.id])
        ret = fn(ctx)
        if hook.mode not in ('replace', 'after') or \
                (ret is None and hook.mode == 'after'):
            return True, None
        width = fld.width if fld is not None else reg.width
        if not isinstance(ret, int) or isinstance(ret, bool):
            raise TypeError(f'{hook.mode} hook returned '
                            f'{type(ret).__name__}, not int')
        if not 0 <= ret < (1 << width):
            raise ValueError(f'{hook.mode} hook returned {ret:#x}, '
                             f'outside {width} bits')
        return True, ret
    except BaseException as e:   # pylint: disable=broad-except
        return False, _failure(hook, e)


def _put_hook(fld: Field | None, cur: int, ret: int) -> int:
    """``cur`` with a register (``fld`` None) or field hook result."""
    if fld is None:
        return ret
    m = _mask(fld.width, fld.lsb)
    return (cur & ~m) | (ret << fld.lsb)


def replace_keys(bindings) -> frozenset:
    """
    The (register, field) keys of the runtime ``replace`` hooks among
    the `HookBinding`s ``bindings`` (field None: a register-level one),
    for `register_masks`; two on one key are `UnsupportedHookError`, as
    in `RegisterDispatcher`.
    """
    keys = set()
    for b in bindings:
        if b.hook.phase == 'runtime' and b.hook.mode == 'replace':
            key = (b.register, b.field)
            if key in keys:
                raise UnsupportedHookError(f'two replace hooks on {b.path}',
                                           at=b.path)
            keys.add(key)
    return frozenset(keys)


class RegisterDispatcher:
    """
    One device's register block with its runtime hooks (module doc).

    Built from a `MachineIR` (validated with `validate_hooks`) and a
    device id; ``resolver`` turns a callable path into a callable.
    """

    def __init__(self, machine: MachineIR, device: str, *,
                 resolver: Callable[[str], Callable] = import_callable):
        bindings = [b for b in validate_hooks(machine)
                    if b.hook.phase == 'runtime' and b.device == device
                    and b.kind in ('register', 'field')]
        devs = [d for d in machine.devices if d.id == device]
        if len(devs) != 1 or devs[0].registers is None:
            raise UnknownReferenceError(f'no device {device!r} with a '
                                        'register block', at=device)
        self.device = devs[0]
        blk = self.device.registers
        self._big = blk.endian == 'big'
        self._regs = _block_regs(blk, device, replace_keys(bindings))
        by_name = {_qname(x.reg): x for x in self._regs}
        self._state = {}
        for b in bindings:
            entry = by_name[b.register]
            if entry.hooks is None:
                entry.hooks = {m: [] for m in _RUNTIME_MODES}
            fld = None
            if b.field is not None:
                fld = next(f for f in entry.reg.fields if f.name == b.field)
            fn = resolver(b.hook.callable)
            if not callable(fn):
                raise UnsupportedHookError(f'{b.hook.callable!r} did not '
                                           'resolve to a callable', at=b.path)
            self._state[b.hook.id] = {}
            entry.hooks[b.hook.mode].append((b.hook, fld, fn))
        for x in self._regs:
            if x.hooks:
                for m in _RUNTIME_MODES:
                    x.hooks[m].sort(key=lambda h: h[1] is not None)
        self._values = {}
        self._busy = False
        self.reset()

    def reset(self) -> None:
        """
        Restore every register to its ``reset`` value (masked to its
        width, as QEMU's ``register_reset``; ``reset_mask`` is
        validation metadata and not applied) and give every hook a
        fresh, empty ``state`` dict: hook state is model state.
        """
        self._values = {x.path: x.reg.reset & x.wmask for x in self._regs}
        for k in self._state:
            self._state[k] = {}

    def peek(self, register: str) -> int:
        """The stored value of the register named (qualified) ``register``."""
        return self._values[f'{self.device.id}.{_REGS}{register}']

    def hook_state(self, hook_id: str) -> dict:
        """The per-hook state dict of this dispatcher."""
        return self._state[hook_id]

    def _find(self, offset: int, size: int):
        for x in self._regs:
            if x.reg.offset <= offset and \
                    offset + size <= x.reg.offset + x.nbytes:
                return x
        return None

    def _uncovered(self, offset: int, size: int, write: bool) -> AccessResult:
        what = 'write' if write else 'read'
        return AccessResult(0, MEMTX_OK, diagnostic=Diagnostic(
            'warning', 'REG-UNCOVERED', f'{self.device.id}+{offset:#x}',
            f'{what} of {size} bytes at {offset:#x} hits no register'))

    def read(self, offset: int, size: int) -> AccessResult:
        """Read ``size`` bytes at block offset ``offset``."""
        return self._access(offset, size, None)

    def write(self, offset: int, value: int, size: int) -> AccessResult:
        """Write ``value`` (``size`` bytes) at block offset ``offset``."""
        return self._access(offset, size, value)

    def _access(self, offset: int, size: int, data: int | None):
        if self._busy:
            return AccessResult(0, MEMTX_ACCESS_ERROR)
        if not isinstance(size, int) or size not in (1, 2, 4, 8) or \
                not isinstance(offset, int) or \
                (data is not None and not isinstance(data, int)):
            return AccessResult(0, MEMTX_ERROR)
        x = self._find(offset, size)
        if x is None:
            return self._uncovered(offset, size, data is not None)
        rel = offset - x.reg.offset
        shift = 8 * (x.nbytes - rel - size if self._big else rel)
        lane = _mask(8 * size, shift)
        old = self._values[x.path]
        if data is None:
            full = None
        else:
            full = (old & ~lane) | ((data << shift) & lane)
        if x.hooks is None:
            # Fast path: no hook on this register, no Python callback.
            if full is None:
                v = self._read_default(x, old, lane)
                return AccessResult((v & lane) >> shift)
            self._values[x.path] = self._write_default(x, old, full, lane)
            return AccessResult(0)
        self._busy = True
        try:
            return self._hooked(x, offset, size, old, full, lane, shift)
        finally:
            self._busy = False

    def _read_default(self, x: _Reg, old: int, lane: int) -> int:
        """
        The read value (write-only bits read 0); clear-on-read clears
        only the bits read (``cor & re`` in QEMU's ``register_read``).
        """
        if x.cor & lane:
            self._values[x.path] = old & ~(x.cor & lane)
        return old & ~x.wo

    @staticmethod
    def _write_default(x: _Reg, old: int, full: int, lane: int) -> int:
        """QEMU's ``register_write`` with ``we`` the written lane."""
        no_w = x.ro | x.w1c | ~lane
        new = (full & ~no_w) | (old & no_w)
        new &= ~(full & lane & x.w1c)
        return new & x.wmask

    def _call(self, hook: Hook, fld: Field | None, fn: Callable,
              x: _Reg, offset: int, size: int, write: bool, value: int,
              old: int):
        """Run one hook; returns (ok, returned value or failure)."""
        return _run_hook(self.device.id, self._state, hook, fld, fn, x.reg,
                         offset, size, write, value, old)

    @staticmethod
    def _put(fld: Field | None, cur: int, ret: int) -> int:
        return _put_hook(fld, cur, ret)

    def _hooked(self, x: _Reg, offset: int, size: int, old: int,
                full: int | None, lane: int, shift: int) -> AccessResult:
        write = full is not None
        cur = full if write else old
        hooks = x.hooks

        def fail(err):
            return AccessResult(0, err[0], err[1])

        for hook, fld, fn in hooks['before']:
            ok, ret = self._call(hook, fld, fn, x, offset, size, write, cur,
                                 old)
            if not ok:
                return fail(ret)
        if not any(f is None for _, f, _ in hooks['replace']):
            cur = (self._write_default(x, old, cur, lane) if write
                   else self._read_default(x, old, lane))
        for hook, fld, fn in hooks['replace']:
            ok, ret = self._call(hook, fld, fn, x, offset, size, write,
                                 full if write else cur, old)
            if not ok:
                return fail(ret)
            cur = self._put(fld, cur, ret)
        if write:
            self._values[x.path] = cur
        for hook, fld, fn in hooks['after']:
            ok, ret = self._call(hook, fld, fn, x, offset, size, write, cur,
                                 old)
            if not ok:
                return fail(ret)
            if ret is not None:
                cur = self._put(fld, cur, ret)
                if write:
                    self._values[x.path] = cur
        for hook, fld, fn in hooks['observe']:
            ok, ret = self._call(hook, fld, fn, x, offset, size, write, cur,
                                 old)
            if not ok:
                return fail(ret)
        return AccessResult(0 if write else (cur & lane) >> shift)
