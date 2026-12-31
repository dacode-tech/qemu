# SPDX-License-Identifier: GPL-2.0-or-later
"""
pyqemu.overrides: overrides, hook validation and register hooks (U23).

The pure-Python layer of U23 over the machine IR of `pyqemu.ir`
(.agents/knowledge/patterns/machine-definition-schema.md sections 2.5,
4.3, 4.5; OC6-B, OC8, OC11; D3, D4, D18).  The module itself imports
only the standard library, `pyqemu.ir` and `pyqemu.peripheral`: no
extension and no ``pyqemu.board``/``pyqemu.qemu``.  Importing it still
runs the ``pyqemu`` package ``__init__``, which imports the pure-Python
``qemu.qmp`` client module (as for `pyqemu.ir`).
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

Targets (section 2.5; machine-level targets ``qemu:D38`` option B):
``node`` (a ``DeviceNode.id``), a register as
``node.REG`` or ``node.registers.REG``, and a field as
``node.REG.FIELD`` or ``node.registers.REG.FIELD``.  ``REG`` is the
register's qualified name, its ``cluster_path`` and ``name`` joined with
dots (``CH[0].CFG``); a bare name is accepted when it is unique in the
block.  Every reading of the target is tried; one that matches no
element, or more than one, is `OverrideError`.  Report paths are
canonical: ``node``, ``node.registers.REG``, ``node.REG.FIELD``.
A hook is named ``node#HOOK`` (a hook in ``node``'s ``hooks``) or
``#HOOK`` (a machine-level hook), ``HOOK`` its ``Hook.id``; that is
also its report path.  A hook path is a target of ``delete`` only
(``add`` targets the owning device, below).

A machine-level element is ``SECTION.ID``: ``SECTION`` is the
`MachineIR` tuple that holds it - ``memory`` (`MemoryNode`),
``views`` (`ViewNode`), ``shared_memory`` (`SharedRAM`), ``buses``
(`BusNode`), ``clocks`` (`ClockNode`), ``controllers``
(`InterruptController`), ``irq_links`` (`IRQLink`), ``can_buses``
(`CanBusNode`, D77 O12) or ``netdevs`` (`NetdevSpec`, D92 Q7) - and
``ID`` its
whole ``id`` (which may contain dots); that is also its report path and
the report ``kind`` is ``memory``, ``view``, ``shared_ram``, ``bus``,
``clock``, ``controller``, ``irq_link``, ``can_bus`` or ``netdev``.
The ``boot`` singleton
target is written ``boot``: ``add`` creates it when absent, and its
report path and kind are ``boot`` (D69).  An IRQ link whose ``id`` is
None is anonymous: no target names it, and an ``add`` or ``replace``
must give the link an id
(`OverrideError`), so an anonymous imported link is changed through its
source (or a device ``irq_out``/``irq_in`` merge), not by an override.
Device ids and machine sections share one namespace of targets: every
reading of a target (device, register, field, machine element) is
tried, and a target with two readings (a device ``clocks`` with a
register ``X`` and a clock ``X``) is ambiguous, `OverrideError`; there
is no precedence.  A device's ``clock_out``, ``bus``,
``bus_address`` and ``links`` are device ``merge`` keys (or part of a
device ``replace``), not sub-targets: ``#`` stays the hook separator.
A ``links`` mapping value ``None`` deletes a declared link.
``#`` is reserved for hook paths: a machine-level element that an
``add``, ``replace`` or ``merge`` produces with a ``#`` in its ``id``
is `SchemaError`, since no target could name it (every non-``add``
target with a ``#`` is a hook path).  Since ``qemu:D42`` (every
element addressable; ``qemu:U24``) the same holds for every other
element an override creates: a device, register block, register
(name or cluster path), field or hook that an ``add``, ``replace``
or a register ``fields`` merge produces with a ``#`` in its id is
`SchemaError`, and the validation pass of `pyqemu.construct` refuses
such an id anywhere in the machine.

- ``replace``: ``value`` is an element of the target's type
  (`DeviceNode`, `Register`, `Field` or the section's type).  It may
  rename the element (section 4.3) unless the new name exists in its
  namespace (the device ids, the block's registers, the register's
  fields, the section's ids).
- ``merge``: ``value`` is a mapping of attribute names to new values,
  restricted to the OC8 allowlist: a device's ``props`` and
  ``clock_in`` (mapping update), ``mmio`` (keyed by ``region``),
  ``irq_out``/``irq_in`` (keyed by ``name``); a register's ``access``,
  ``reset``, ``reset_mask`` and ``fields`` (keyed by ``name``); a
  field's ``access``.  ``qemu:D38`` option B adds a device's
  ``clock_out`` (mapping update), ``bus`` and ``bus_address`` (plain
  values; None for the system bus or no address), and per machine kind
  (plain attribute updates): a memory node's ``base``, ``size``,
  ``priority``, ``container``, ``alias_of``, ``alias_offset`` and
  ``read_only``; a view's ``base`` and ``base_priority``; a shared
  RAM's ``size``; a boot's ``mode``, ``entry_cpu``, ``images`` and
  ``direct``; a clock's ``hz``, ``source``, ``period_mul`` and
  ``period_div``; a bus's ``provider`` and ``local_name``; a
  controller's ``device``, ``num_lines`` and ``line_names``; an IRQ
  link's ``source`` and ``target`` (`IRQRef`s); a CAN bus's ``host``
  (a `CanHostSpec` or None).  An identity attribute
  (``id``, ``name``, ``cluster_path``, ``array_index``) or any other key
  (a node's ``kind``, a memory node's ``owner``) is `OverrideError`:
  a ``kind`` changes by ``replace``.
- ``delete``: removes an existing element: a device, register or field,
  or a hook (``node#HOOK``, ``#HOOK``; ``qemu:D40`` option B).  A
  missing element, a hook path whose device or hook does not exist, and
  one that names several hooks (an IR that repeats a hook id in one
  owner) are `OverrideError`.  Deleting a device, register or field
  cascades to the hooks only (D40 B): every hook of the machine or of
  any device whose target, resolved before the delete, is the deleted
  element or lies inside it - and, for a device, every hook the device
  owns - is deleted with it (a hook whose target is ambiguous is
  deleted when any of its readings is affected, so that no hook
  silently binds to another element afterwards).  Each such hook gets
  its own `MergeEntry` (``op`` ``delete``, ``kind`` ``hook``, its hook
  path, ``cascade`` the canonical path of the deleted element), right
  after the entry of the delete, in a fixed order: machine-level hooks
  first in tuple order, then the devices' hooks in device and tuple
  order.  Nothing else cascades: IRQ links, clock and bus references,
  controllers and memory mappings (``alias_of``, containers) that name
  the deleted element are left dangling: reported below when an
  override touched the referring element, else by the validation pass.
  A ``replace`` cascades nothing either (a device ``replace`` drops the
  device's hooks with the old value, as before).  Deleting a
  machine-level element (``SECTION.ID``) cascades to nothing: no hook
  targets one, and the references to it are left as above.
- ``add``: ``value`` is a `DeviceNode` (target its id), a `Register`
  (``node.REG``), a `Field` (``node.REG.NAME``), a `Hook` attached to
  a device (target the device id; the hook's own target must lie inside
  it) or a machine-level element (target ``SECTION.ID`` of its type and
  id).  An existing name in the same namespace is `OverrideError`.  A
  hook cannot be replaced or merged by an override, nor added at
  machine level, in v0: a device hook is changed by a delete and an add.

Machine tuples keep their order: a ``replace`` or ``merge`` stays in
place, a ``delete`` removes the element, an ``add`` appends it (as for
devices; registers stay sorted by offset and fields by ``lsb``).

Every changed or added element gets the override's ``provenance``,
including the fields and MMIO mappings a merge brings in and every
nested element of an added device or register (MMIO mappings, register
block, registers, fields, hooks); the
`MergeEntry` keeps the prior element and its provenance and source
(that of the nearest enclosing element when the element records none,
as for SVD fields; a machine-level element has no enclosing element),
so an imported (``svd``/``dts``/``alias``) value is told apart from an
override.

Validation (``qemu:D38`` option B).  A malformed override, an
unresolved or ambiguous target, a wrong element type, an identity or
non-allowlisted merge key, a duplicate add and a missing delete are
`OverrideError`.  The OC8 device, register and field keys keep their
U23 checks (a bad merge value is `OverrideError`, as ``qemu:D42``
keeps it); a bad value of a ``qemu:D38`` target (below, including a
device's ``clock_out``, ``bus``, ``bus_address`` and ``links``) is
`SchemaError`.
Nothing else of those elements is validated here: their cross
references, overlaps and field ranges, and register blocks
(`RegisterSchemaError`, raised by the SVD importer and
`pyqemu.regblock.descriptor`), are the validation pass.  The D38
targets are validated when applied:

- the value of every machine-level element an ``add``, ``replace`` or
  ``merge`` produces, and the ``clock_out``, ``bus`` and
  ``bus_address`` of a device an ``add``, ``replace`` or one of those
  merge keys produces, against the section 2.2/2.3 rules: no ``#`` in a
  machine-level ``id``; ``kind`` values; memory ``base >= 0``,
  ``size > 0``, no 64-bit wrap, an int ``priority``, ``container`` None
  or an id, ``owner`` None (v0), ``alias_of`` set iff ``kind`` is
  ``alias`` (and then an id), ``alias_offset >= 0``, a bool
  ``read_only``; a source clock's
  ``0 <= hz <= 2**32 - 1`` and no ``source``, a derived clock's
  ``source`` and no ``hz``, ``period_mul >= 0``, ``period_div > 0``; a
  ``sysbus`` with no provider, any other bus with one and a
  ``local_name`` (the provider's child bus name, as the validation
  pass requires), a sysbus's ``local_name`` None or a name; a
  controller's ``device`` id, ``num_lines > 0`` and
  ``line_names`` names; an IRQ link's `IRQRef`s (device id, line
  ``>= 0`` or a name, ``irq``/``gpio``); ``clock_out`` names to names,
  ``bus`` a bus id or None, ``bus_address`` None or an int in
  ``0 .. 0xffff_ffff`` with a ``bus`` (``qemu:D43``).  A violation is
  `SchemaError`, raised at once.
- after the last override, the references of every such element that
  still exists (its last override's locator in ``at``): a memory
  ``container`` (a memory node or a view), ``alias_of`` (a memory
  node, shared memory or a device), a derived clock's ``source`` (a
  clock), a bus's ``provider``, a controller's ``device``, an IRQ
  link's source and target devices (device ids), a device's ``bus``
  and ``links`` targets (a ``can_bus`` link: a `CanBusNode` id), and
  a boot's ``entry_cpu`` and image ``cpu``/``view`` references.  An
  unresolved one is `UnknownReferenceError`; a ``container`` that is
  not of kind ``container``, a ``container`` or clock ``source``
  cycle and a device with a ``bus_address`` on a ``sysbus`` are
  `SchemaError`.  Checking after the last override makes the
  check independent of override order (a bus may be added after the
  device that names it).  A touched element that still names an
  element a ``delete`` (or a rename) removed is therefore
  `UnknownReferenceError` too.  The locator in ``at`` is that of the
  last override that touched the *referring* element, not of the
  override that removed or renamed the target: after a device rename,
  a touched bus, controller or IRQ link still naming the old id is
  reported at its own override.  Only references from elements no
  override touched - including the dangling references a ``delete`` or
  rename leaves in such untouched elements - stay the validation
  pass's (`pyqemu.construct.validate_machine`, ``qemu:U24``), as do
  line ranges against controllers and device outputs, alignment,
  overlaps, the bus kind's ``bus_address`` convention and range
  (``qemu:D43``), the meaning of a ``clock_out`` value (``qemu:D42``: local
  output name to QOM output clock name) and these alias rules (section
  2.2), which the code here accepts: an alias of itself, an
  ``alias_of`` cycle, and an alias that would contain its own
  container.

Machine ``props``, ``firmware``, ``ports`` and ``hooks`` (other than a
machine hook ``delete``) and a device's ``enabled`` are not override
targets.  Implementation selection is a device ``replace``.

CAN wiring (D77 O12)
--------------------

``can_overrides(machine, can) -> tuple[Override, ...]`` turns the spawn
option ``can={'fdcan1': 'vcan0'}`` into ``can_buses`` adds and device
``links`` merges (``canbus``: ``LinkRef(can_bus=...)``), to pass as
``prepare(..., extra=...)``; a `CanBusNode` is checked by
`can_bus_problem` (QOM object id, ``socketcan`` host spec).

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
`SourceSelection` are IR value types of `pyqemu.ir` (section 2.5,
``qemu:D40`` option B); this module re-exports the same classes for
its existing importers.

Hooks
=====

``validate_hooks(machine) -> tuple[HookBinding, ...]`` checks every
`Hook` of the machine and its devices (section 2.5, OC6-B) and returns
its resolved binding, or raises: a duplicate hook id is
`DuplicateNameError`; a target that does not resolve (or a device hook
that targets outside its device) is `UnknownReferenceError` (section
2.7; an override's own target stays `OverrideError`); every other bad
shape is `UnsupportedHookError` - unknown phase or mode, a
construct-phase hook whose mode is not ``construct`` or a runtime hook
whose mode is (``qemu:D43``), a callable
that is not ``module:function`` or ``module:Class.method``, a non-scalar
``config``, a bad ``provenance``, a machine-level runtime hook (machine
hooks are construction-time only, section 2.1), a runtime hook on a
device node that is not ``impl == "python"``, does not name a
`Peripheral` method (``read``, ``write``, ``reset``, ``realize``,
``unrealize``) of the device's ``python.class_ref`` class, and a
runtime register/field hook on a block whose device is
not C (``qom`` or ``svd_stub``).  Construction hooks are validated but
never run by this module (`pyqemu.construct` calls each once in
``build(m)``).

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
not modelled unless a ``replace`` hook covers those bits - a
register-level one the whole register, a field one its field - or an
override changes the rule.  Per ``qemu:D40`` option B this is a
per-register diagnostic, not a whole-block error: each field, and the
bits of a register no field covers, with such a rule gets one
``warning`` `Diagnostic` with code ``REG-UNMODELLED`` (``at`` the field
path ``node.REG.FIELD`` or the register path ``node.registers.REG``,
the message naming every rule it lacks), and its register is
*unmodelled*.  The register is the unit of the fallback, because the C
register block (U257) applies its masks per register: an unmodelled
register is left out of `register_masks` (so the C block treats it as
the D3/OC2 uncovered case), and the dispatcher answers an access to it
as the C block does - it reads 0, ignores the write, returns
``MEMTX_OK`` and an ``REG-UNMODELLED`` warning at the register path,
stores nothing and runs none of its hooks; each runtime hook on it gets
a ``REG-HOOK-UNBOUND`` warning (``at`` the hook's target path) and is
not imported.  Every other register keeps its default behaviour and its
hooks.  ``RegisterDispatcher.diagnostics`` and `register_rules` list
the diagnostics in register offset order (fields in declaration order,
then the uncovered bits), hook diagnostics last in binding order.  An
access must lie inside one register; anything else is not a fault
(D3): it reads 0, ignores the write and returns a ``REG-UNCOVERED``
warning.  Registers may be given in any order; overlapping ones are
`RegisterConflictError`, which still fails the whole block.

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
it is never truncated.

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
from typing import Any

from .ir import (
    Access, BootSpec, BusNode, ClockNode, ClockRef, Diagnostic, DeviceNode,
    DirectBoot, DuplicateNameError, Field, FirmwareImage, FrozenMap,
    FrozenValue, Hook, ImportMismatchError, InterruptController, IRQInput,
    IRQLink, IRQOutput, IRQRef, LINK_KINDS, LinkRef, MachineIR, MemoryNode,
    MMIOMapping, CanBusNode, CanHostSpec, NetdevSpec, netdev_problem,
    valid_can_ifname,
    Override, OverrideError, Provenance, ReadAction, Register, RegisterBlock,
    RegisterConflictError, SchemaError, SharedRAM, SourceMismatch,
    SourceRef, SourceSelection, UnknownReferenceError, UnsupportedHookError,
    ViewNode, WriteAction, _link_ref,
)
from .peripheral import (
    MEMTX_ACCESS_ERROR, MEMTX_ERROR, MEMTX_OK, PeripheralAccessError,
)

__all__ = (
    # re-exported from pyqemu.ir (D40 B): the same classes
    'SourceSelection', 'SourceMismatch',
    'Selection', 'MergeEntry', 'MergeReport', 'OverrideResult',
    'apply_overrides', 'can_overrides', 'can_bus_problem',
    'HookBinding', 'validate_hooks', 'import_callable',
    'HookContext', 'HookFailure', 'AccessResult', 'RegisterDispatcher',
    'RegisterMasks', 'RegisterRules', 'register_masks', 'register_rules',
    'replace_keys', 'unbound_hooks',
)

_OPS = ('replace', 'merge', 'delete', 'add')
_PHASES = ('construct', 'runtime')
_MODES = ('construct', 'replace', 'before', 'after', 'observe')
_RUNTIME_MODES = ('replace', 'before', 'after', 'observe')
_METHODS = ('read', 'write', 'reset', 'realize', 'unrealize')
_C_IMPLS = ('qom', 'svd_stub')
_REGS = 'registers.'

_WIRING = frozenset({'clock_out', 'bus', 'bus_address', 'links'})
_MERGE_KEYS = FrozenMap({
    'device': frozenset({'props', 'clock_in', 'mmio', 'irq_out',
                         'irq_in'}) | _WIRING,
    'register': frozenset({'access', 'reset', 'reset_mask', 'fields'}),
    'field': frozenset({'access'}),
    'memory': frozenset({'base', 'size', 'priority', 'container',
                         'alias_of', 'alias_offset', 'read_only'}),
    'view': frozenset({'base', 'base_priority'}),
    'shared_ram': frozenset({'size'}),
    'boot': frozenset({'mode', 'entry_cpu', 'images', 'direct'}),
    'clock': frozenset({'hz', 'source', 'period_mul', 'period_div'}),
    'bus': frozenset({'provider', 'local_name'}),
    'controller': frozenset({'device', 'num_lines', 'line_names'}),
    'irq_link': frozenset({'source', 'target'}),
    'can_bus': frozenset({'host'}),
    'netdev': frozenset({'kind', 'options', 'slirp'}),
})
_IDENTITY = FrozenMap({
    'device': frozenset({'id'}),
    'register': frozenset({'name', 'cluster_path', 'array_index'}),
    'field': frozenset({'name'}),
    'memory': frozenset({'id'}),
    'view': frozenset({'id'}),
    'shared_ram': frozenset({'id'}),
    'boot': frozenset(),
    'clock': frozenset({'id'}),
    'bus': frozenset({'id'}),
    'controller': frozenset({'id'}),
    'irq_link': frozenset({'id'}),
    'can_bus': frozenset({'id'}),
    'netdev': frozenset({'id'}),
})
# (MachineIR tuple = path section, merge-report kind, element type), in
# MachineIR field order (qemu:D38 option B, D66)
_SECTIONS = (
    ('memory', 'memory', MemoryNode),
    ('views', 'view', ViewNode),
    ('shared_memory', 'shared_ram', SharedRAM),
    ('buses', 'bus', BusNode),
    ('clocks', 'clock', ClockNode),
    ('controllers', 'controller', InterruptController),
    ('irq_links', 'irq_link', IRQLink),
    ('can_buses', 'can_bus', CanBusNode),
    ('netdevs', 'netdev', NetdevSpec),
)
_UINT64 = (1 << 64) - 1
_UINT32 = (1 << 32) - 1
_CLOCK_HZ_MAX = (1 << 32) - 1   # pyqemu/board.py _CLOCK_HZ_MAX
_REGION_ALIGN = 4096            # pyqemu/board.py _REGION_ALIGN
_CALLABLE = re.compile(r'[A-Za-z_]\w*(\.[A-Za-z_]\w*)*'
                       r':[A-Za-z_]\w*(\.[A-Za-z_]\w*)?$')


# Value types (`SourceSelection` and `SourceMismatch` are in pyqemu.ir)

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
    ``field``, ``hook``, ``selection`` or (``qemu:D38`` option B,
    ``qemu:D66``, ``qemu:D69``) a machine-level ``memory``,
    ``view``, ``shared_ram``, ``boot``, ``bus``, ``clock``,
    ``controller`` or ``irq_link`` (path ``SECTION.ID`` or ``boot``).
    ``prior`` is the element before the operation (None for ``add``),
    ``prior_source`` and
    ``prior_provenance`` its provenance (None when it had none);
    the provenance falls back to the nearest enclosing element's when
    the element records none (an imported field, a hook: its owning
    device's); ``result`` the element after it (None for ``delete``).
    ``keys`` are the merged attributes.  ``superseded`` is True when a
    later entry of the same ``kind`` changed the same path (last wins;
    a ``selection`` path ``node#attribute`` and a hook path
    ``node#HOOK`` share a form and are told apart by ``kind``).  ``cascade`` is
    None for the element an override names, and for a hook deleted by
    the cascade of a ``delete`` (D40 B) the canonical path of the
    deleted device, register or field; such an entry shares the
    ``index``, ``target``, ``reason`` and ``provenance`` of its delete.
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
    cascade: str | None = None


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


# Machine-level targets (qemu:D38 option B)

@dataclass(frozen=True)
class _MLoc:
    kind: str
    section: str
    idx: int


@dataclass(frozen=True)
class _BootLoc:
    """The singleton ``boot`` machine element (section 2.5, D38 B)."""


def _mlocate(secs: Mapping, target: str) -> list:
    """
    Every machine-level element ``target`` names: ``SECTION.ID`` with
    ``SECTION`` a `MachineIR` tuple name and ``ID`` the element's whole
    ``id`` (which may contain dots); an anonymous IRQ link never matches.
    """
    sec, dot, ident = target.partition('.')
    for name, kind, _ in _SECTIONS:
        if name == sec and dot and ident:
            return [_MLoc(kind, name, j) for j, e in enumerate(secs[name])
                    if getattr(e, 'id', None) == ident]
    return []


def _section(value: Any) -> tuple | None:
    """The ``(section, kind, type)`` of a machine-level element."""
    return next((s for s in _SECTIONS if isinstance(value, s[2])), None)


def _sid(value: Any) -> bool:
    return isinstance(value, str) and bool(value)


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _schema(ok: bool, kind: str, ident: Any, msg: str, at: str) -> None:
    if not ok:
        raise SchemaError(f'{kind} {ident!r}: {msg}', at=at)


def _check_irq_ref(ref: Any, what: str, ident: Any, at: str) -> None:
    _schema(isinstance(ref, IRQRef), 'irq_link', ident,
            f'{what} must be an IRQRef', at)
    _schema(_sid(ref.device), 'irq_link', ident,
            f'{what}.device must be a device id', at)
    _schema((_is_int(ref.line) and ref.line >= 0) or _sid(ref.line),
            'irq_link', ident,
            f'{what}.line must be a line number >= 0 or a name', at)
    _schema(ref.kind in ('irq', 'gpio'), 'irq_link', ident,
            f'{what}.kind must be "irq" or "gpio"', at)


def _check_firmware_shape(e: Any, at: str) -> None:
    """The `FirmwareImage` shape fields an override checks (D68)."""
    _schema(isinstance(e, FirmwareImage), 'boot', 'boot',
            'images must hold FirmwareImage values', at)
    _schema(isinstance(e.provenance, Provenance), 'boot', 'boot',
            'firmware provenance must be a Provenance', at)
    _schema(_sid(e.path), 'boot', 'boot',
            'firmware path must be a non-empty str', at)
    _schema(e.format in ('elf', 'raw'), 'boot', 'boot',
            f'unknown firmware format {e.format!r}', at)
    _schema(e.cpu is None or _sid(e.cpu), 'boot', 'boot',
            'firmware cpu must be None or a CPU id', at)
    _schema(e.view is None or _sid(e.view), 'boot', 'boot',
            'firmware view must be None or a view id', at)
    _schema(_is_int(e.offset) and 0 <= e.offset <= _UINT64, 'boot', 'boot',
            'firmware offset must be an int >= 0', at)
    _schema(_is_int(e.load_address_offset) and
            0 <= e.load_address_offset <= _UINT64, 'boot', 'boot',
            'load_address_offset must be an int >= 0', at)
    if e.format == 'elf':
        _schema(e.load_address is None, 'boot', 'boot',
                'an ELF image has no load_address', at)
        _schema(e.offset == 0, 'boot', 'boot',
                'an ELF image has no file offset (use '
                'load_address_offset)', at)
    else:
        _schema(_is_int(e.load_address) and
                0 <= e.load_address <= _UINT64, 'boot', 'boot',
                'a raw image needs a load_address', at)
        _schema(e.load_address_offset == 0, 'boot', 'boot',
                'a raw image has no load_address_offset', at)
        _schema(e.cpu is None or e.load_address != 0, 'boot', 'boot',
                'a raw image at 0 with a cpu cannot set the PC to 0', at)


def _check_boot_shape(e: Any, at: str) -> None:
    """The `BootSpec` shape rules an override checks (D69)."""
    _schema(isinstance(e, BootSpec), 'boot', 'boot',
            'boot must be a BootSpec', at)
    _schema(e.mode in ('firmware', 'direct'), 'boot', 'boot',
            f'unknown boot mode {e.mode!r}', at)
    _schema(e.entry_cpu is None or _sid(e.entry_cpu), 'boot', 'boot',
            'entry_cpu must be None or a CPU id', at)
    for im in e.images:
        _check_firmware_shape(im, at)
    if e.direct is not None:
        d = e.direct
        _schema(isinstance(d, DirectBoot), 'boot', 'boot',
                'direct must be a DirectBoot', at)
        _schema(_sid(d.kernel), 'boot', 'boot',
                'direct.kernel must be a non-empty str', at)
        _schema(d.initrd is None or _sid(d.initrd), 'boot', 'boot',
                'direct.initrd must be None or a non-empty str', at)
        _schema(d.dtb is None or _sid(d.dtb) or
                isinstance(d.dtb, SourceRef), 'boot', 'boot',
                'direct.dtb must be None, a non-empty path or a SourceRef',
                at)
        _schema(d.cmdline is None or isinstance(d.cmdline, str), 'boot',
                'boot', 'direct.cmdline must be None or a str', at)
        _schema(isinstance(d.secure_boot, bool), 'boot', 'boot',
                'direct.secure_boot must be a bool', at)
        _schema(d.psci_conduit in ('disabled', 'smc', 'hvc', None), 'boot',
                'boot', f'unknown psci_conduit {d.psci_conduit!r}', at)
    if e.mode == 'firmware':
        _schema(e.direct is None, 'boot', 'boot',
                'a firmware boot has no direct block', at)
    else:
        _schema(e.direct is not None, 'boot', 'boot',
                'a direct boot needs its direct block', at)
        _schema(_sid(e.entry_cpu), 'boot', 'boot',
                'a direct boot needs entry_cpu', at)


def _check_element(kind: str, e: Any, at: str) -> None:
    """
    The section 2.2/2.3 shape and range rules of one machine-level
    element, as `SchemaError`; references are `_check_refs`'.
    """
    i = 'boot' if kind == 'boot' else e.id
    _schema(kind == 'boot' or not isinstance(i, str) or '#' not in i, kind,
            i, 'id must not contain "#" (reserved for hook paths)', at)
    if kind == 'view':
        _schema(_sid(e.id), kind, i, 'id must be a non-empty str', at)
        _schema(e.base in ('system', None), kind, i,
                'base must be "system" or None', at)
        _schema(_is_int(e.base_priority), kind, i,
                'base_priority must be an int', at)
    elif kind == 'shared_ram':
        _schema(_sid(e.id), kind, i, 'id must be a non-empty str', at)
        _schema(_is_int(e.size) and e.size > 0 and e.size <= _UINT64, kind,
                i, 'size must be an int in (0, 2**64)', at)
        _schema(e.size % _REGION_ALIGN == 0, kind, i,
                f'size must be a multiple of {_REGION_ALIGN:#x}', at)
    elif kind == 'boot':
        _check_boot_shape(e, at)
    elif kind == 'memory':
        _schema(e.kind in ('ram', 'rom', 'alias', 'container'), kind, i,
                f'unknown kind {e.kind!r}', at)
        _schema(_is_int(e.base) and e.base >= 0, kind, i,
                'base must be an int >= 0', at)
        _schema(_is_int(e.size) and e.size > 0, kind, i,
                'size must be an int > 0', at)
        _schema(e.base + e.size - 1 <= _UINT64, kind, i,
                'base + size wraps 64 bits', at)
        _schema(_is_int(e.priority), kind, i, 'priority must be an int', at)
        _schema(e.container is None or _sid(e.container), kind, i,
                'container must be None or a memory id', at)
        _schema(e.owner is None, kind, i, 'owner must be None in v0', at)
        _schema((e.kind == 'alias') == (e.alias_of is not None), kind, i,
                'alias_of is required iff kind is "alias"', at)
        _schema(e.alias_of is None or _sid(e.alias_of), kind, i,
                'alias_of must be a memory or device id', at)
        _schema(_is_int(e.alias_offset) and e.alias_offset >= 0, kind, i,
                'alias_offset must be an int >= 0', at)
        _schema(isinstance(e.read_only, bool), kind, i,
                'read_only must be a bool', at)
    elif kind == 'clock':
        _schema(e.kind in ('source', 'derived'), kind, i,
                f'unknown kind {e.kind!r}', at)
        if e.kind == 'source':
            _schema(_is_int(e.hz) and 0 <= e.hz <= _CLOCK_HZ_MAX, kind, i,
                    f'a source clock needs 0 <= hz <= {_CLOCK_HZ_MAX}', at)
            _schema(e.source is None, kind, i,
                    'a source clock has no source', at)
        else:
            _schema(_sid(e.source), kind, i,
                    'a derived clock needs a source clock id', at)
            _schema(e.hz is None, kind, i, 'a derived clock has no hz', at)
        _schema(_is_int(e.period_mul) and e.period_mul >= 0, kind, i,
                'period_mul must be an int >= 0', at)
        _schema(_is_int(e.period_div) and e.period_div > 0, kind, i,
                'period_div must be an int > 0', at)
    elif kind == 'bus':
        _schema(_sid(e.kind), kind, i, 'kind must be a bus type name', at)
        if e.kind == 'sysbus':
            _schema(e.provider is None, kind, i,
                    'a sysbus has no provider', at)
        else:
            _schema(_sid(e.provider), kind, i,
                    f'a {e.kind!r} bus needs a provider device id', at)
            _schema(_sid(e.local_name), kind, i,
                    f'a {e.kind!r} bus needs local_name, the provider\'s '
                    'child bus name (the schema defines no default)', at)
        _schema(e.local_name is None or _sid(e.local_name), kind, i,
                'local_name must be None or a name', at)
    elif kind == 'controller':
        _schema(_sid(e.device), kind, i, 'device must be a device id', at)
        _schema(_is_int(e.num_lines) and e.num_lines > 0, kind, i,
                'num_lines must be an int > 0', at)
        _schema(all(_sid(n) for n in e.line_names), kind, i,
                'line_names must be names', at)
    elif kind == 'can_bus':
        problem = can_bus_problem(e)
        _schema(problem is None, kind, i, problem or '', at)
    elif kind == 'netdev':
        problem = netdev_problem(e.id, e.kind, e.options, e.slirp)
        _schema(problem is None, kind, i, problem or '', at)
    else:
        _check_irq_ref(e.source, 'source', i, at)
        _check_irq_ref(e.target, 'target', i, at)


_OBJECT_ID = re.compile(r'[A-Za-z][A-Za-z0-9_.-]*\Z')


def can_bus_problem(e: Any) -> str | None:
    """
    What is wrong with the shape of `CanBusNode` ``e`` (D77 O12), or
    None: its ``id`` is a QOM ``/objects`` id (a letter, then letters,
    digits, ``-``, ``.`` or ``_``: ``Machine.add_can_bus``), its
    ``host`` None or a `CanHostSpec` of kind ``socketcan`` with a valid
    interface name (`pyqemu.ir.valid_can_ifname`) and bool flags.
    Shared with the validation pass of `pyqemu.construct`.
    """
    if not isinstance(e, CanBusNode):
        return f'not a CanBusNode: {type(e).__name__}'
    if not isinstance(e.id, str) or not _OBJECT_ID.match(e.id):
        return (f'CAN bus id {e.id!r} is not a QOM object id (a letter, '
                'then letters, digits, "-", "." or "_")')
    h = e.host
    if h is None:
        return None
    if not isinstance(h, CanHostSpec):
        return 'host must be None or a CanHostSpec'
    if h.kind != 'socketcan':
        return f'host kind {h.kind!r} is not "socketcan"'
    if not valid_can_ifname(h.ifname):
        return f'host ifname {h.ifname!r} is not a network interface name'
    if not isinstance(h.ensure_fd, bool) or \
            not isinstance(h.error_frames, bool):
        return 'host ensure_fd and error_frames must be bools'
    return None


def _element_ids(elem: Any) -> Any:
    """
    ``(what, id)`` of ``elem`` and of every element nested in it whose id
    is part of an override target or hook path: a device, its hooks,
    register block, registers (names and cluster path) and fields.
    """
    if isinstance(elem, DeviceNode):
        yield 'device', elem.id
        for h in elem.hooks:
            yield from _element_ids(h)
        if elem.registers is not None:
            yield from _element_ids(elem.registers)
    elif isinstance(elem, RegisterBlock):
        yield 'register block', elem.id
        for r in elem.registers:
            yield from _element_ids(r)
    elif isinstance(elem, Register):
        yield 'register', elem.name
        for c in elem.cluster_path:
            yield 'cluster', c
        for f in elem.fields:
            yield from _element_ids(f)
    elif isinstance(elem, Field):
        yield 'field', elem.name
    elif isinstance(elem, Hook):
        yield 'hook', elem.id


def _check_no_hash(elem: Any, at: str) -> None:
    """
    `SchemaError` when ``elem`` or an element nested in it has a ``#`` in
    its id: ``#`` separates a hook path, so no target could name it
    (``qemu:D42``: every element is addressable).
    """
    for what, ident in _element_ids(elem):
        if isinstance(ident, str) and '#' in ident:
            raise SchemaError(f'{what} {ident!r}: an id must not contain '
                              '"#" (reserved for hook paths)', at=at)


def _check_wiring(dev: DeviceNode, at: str) -> None:
    """A device's ``clock_out``, ``bus``, ``bus_address`` and ``links``."""
    i = dev.id
    _schema(all(_sid(k) and _sid(v) for k, v in dev.clock_out.items()),
            'device', i, 'clock_out must map names to names', at)
    _schema(dev.bus is None or _sid(dev.bus), 'device', i,
            'bus must be None or a bus id', at)
    _schema(dev.bus_address is None or (_is_int(dev.bus_address) and
                                        0 <= dev.bus_address <= _UINT32),
            'device', i, 'bus_address must be None or an int in '
            '[0, 0xffffffff]', at)
    _schema(dev.bus_address is None or dev.bus is not None, 'device', i,
            'bus_address needs a bus (the device\'s address on it)', at)
    for name, ref in dev.links.items():
        _schema(_sid(name), 'device', i,
                'links must map names to LinkRefs', at)
        _schema(isinstance(ref, LinkRef), 'device', i,
                f'links.{name} must be a LinkRef', at)
        fields = [f for f in LINK_KINDS if getattr(ref, f) is not None]
        _schema(len(fields) == 1, 'device', i,
                f'links.{name}: a LinkRef names exactly one of view, '
                'memory, device or can_bus', at)
        _schema(_sid(getattr(ref, fields[0])), 'device', i,
                f'links.{name}.{fields[0]} must be a non-empty id', at)


def _chain(nodes: Mapping, start: Any, link: str, kind: str,
           at: str) -> None:
    """
    Follow ``link`` (a clock's ``source``, a memory node's
    ``container``) from ``start``; a cycle is `SchemaError`.  An
    unresolved link further up is not ``start``'s error.
    """
    seen, cur = {start.id}, start
    while getattr(cur, link) is not None:
        nxt = nodes.get(getattr(cur, link))
        if nxt is None:
            return
        if nxt.id in seen:
            raise SchemaError(f'{kind} {start.id!r}: {link} cycle through '
                              f'{nxt.id!r}', at=at)
        seen.add(nxt.id)
        cur = nxt


def _check_refs(secs: Mapping, devices: list, touched: Mapping,
                boot: Any) -> None:
    """
    The references of every element an override added, replaced or
    merged that still exists, against the final machine
    (``touched`` maps ``(kind, id)`` to the last override's locator).
    """
    def by_id(items):
        out = {}
        for e in items:
            out.setdefault(e.id, e)
        return out
    mem, clk = by_id(secs['memory']), by_id(secs['clocks'])
    buses = by_id(secs['buses'])
    views = by_id(secs['views'])
    shared = by_id(secs['shared_memory'])
    can_buses = by_id(secs['can_buses'])
    devs = {d.id for d in devices}

    def ref(ok, kind, ident, what, name, at):
        if not ok:
            raise UnknownReferenceError(f'{kind} {ident!r}: {what} {name!r} '
                                        'does not resolve', at=at)
    for name, kind, _ in _SECTIONS:
        for e in secs[name]:
            at = touched.get((kind, e.id))
            if at is None:
                continue
            if kind == 'memory':
                if e.container is not None:
                    c = mem.get(e.container)
                    v = views.get(e.container)
                    ref(c is not None or v is not None, kind, e.id,
                        'container', e.container, at)
                    if c is not None:
                        _schema(c.kind == 'container', kind, e.id,
                                f'container {c.id!r} is a {c.kind!r} node',
                                at)
                        _chain(mem, e, 'container', kind, at)
                if e.alias_of is not None:
                    ref(e.alias_of in mem or e.alias_of in devs or
                        e.alias_of in shared, kind, e.id, 'alias_of',
                        e.alias_of, at)
            elif kind in ('view', 'shared_ram', 'can_bus', 'netdev'):
                continue
            elif kind == 'clock':
                if e.source is not None:
                    ref(e.source in clk, kind, e.id, 'source', e.source, at)
                    _chain(clk, e, 'source', kind, at)
            elif kind == 'bus':
                if e.provider is not None:
                    ref(e.provider in devs, kind, e.id, 'provider',
                        e.provider, at)
            elif kind == 'controller':
                ref(e.device in devs, kind, e.id, 'device', e.device, at)
            else:
                for what in ('source', 'target'):
                    d = getattr(e, what).device
                    ref(d in devs, kind, e.id, f'{what}.device', d, at)
    for d in devices:
        at = touched.get(('device', d.id))
        if at is None:
            continue
        if d.bus is not None:
            ref(d.bus in buses, 'device', d.id, 'bus', d.bus, at)
            _schema(d.bus_address is None or buses[d.bus].kind != 'sysbus',
                    'device', d.id, f'bus_address on the sysbus {d.bus!r}: '
                    'a sysbus device is placed by its mmio mappings', at)
        for lname, lref in d.links.items():
            what = f'links.{lname}'
            lref = _link_ref(lref)
            if not isinstance(lref, LinkRef):
                continue
            if lref.view is not None:
                ref(lref.view in views, 'device', d.id, what, lref.view, at)
            elif lref.memory is not None:
                ref(lref.memory in mem or lref.memory in shared, 'device',
                    d.id, what, lref.memory, at)
            elif lref.can_bus is not None:
                ref(lref.can_bus in can_buses, 'device', d.id, what,
                    lref.can_bus, at)
            elif lref.device is not None:
                ref(lref.device in devs, 'device', d.id, what, lref.device,
                    at)
                tgt = next((x for x in devices
                            if x.id == lref.device), None)
                if tgt is not None:
                    _schema(tgt.role != 'cpu', 'device', d.id,
                            f'{what}: a device link cannot target CPU '
                            f'{lref.device!r}', at)
    b_at = touched.get(('boot', 'boot'))
    if b_at is not None and boot is not None:
        if boot.entry_cpu is not None:
            ref(boot.entry_cpu in devs, 'boot', 'boot', 'entry_cpu',
                boot.entry_cpu, b_at)
            tgt = next((x for x in devices if x.id == boot.entry_cpu), None)
            if tgt is not None:
                _schema(tgt.role == 'cpu', 'boot', 'boot',
                        f'entry_cpu {boot.entry_cpu!r} is not a CPU', b_at)
        for i, im in enumerate(boot.images):
            if im.view is not None:
                ref(im.view in views, 'boot', f'images[{i}]', 'view',
                    im.view, b_at)
            if im.cpu is not None:
                ref(im.cpu in devs, 'boot', f'images[{i}]', 'cpu', im.cpu,
                    b_at)
                tgt = next((x for x in devices if x.id == im.cpu), None)
                if tgt is not None:
                    _schema(tgt.role == 'cpu', 'boot', f'images[{i}]',
                            f'cpu {im.cpu!r} is not a CPU', b_at)


def _merge_machine(kind: str, elem: Any, value: Any, at: str,
                   prov: Provenance) -> tuple:
    """A merge of a machine-level element: plain attribute updates."""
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
    new = _stamp(dataclasses.replace(elem, **value), prov)
    _check_element(kind, new, at)
    return new, keys


def _apply_machine(secs: Mapping, loc: _MLoc, o: Override, index: int,
                   at: str, touched: dict) -> list:
    """``replace``, ``merge`` or ``delete`` of a machine-level element."""
    items = secs[loc.section]
    prior = items[loc.idx]
    kind, keys = loc.kind, ()
    path = f'{loc.section}.{prior.id}'
    prov = prior.provenance if isinstance(prior.provenance,
                                          Provenance) else None
    touched.pop((kind, prior.id), None)
    if o.op == 'delete':
        if o.value is not None:
            raise OverrideError('delete takes no value', at=at)
        del items[loc.idx]
        result = None
    else:
        if o.op == 'replace':
            typ = _section(o.value)
            if typ is None or typ[1] != kind:
                want = next(s[2] for s in _SECTIONS if s[1] == kind)
                raise OverrideError(f'replace of a {kind} needs a '
                                    f'{want.__name__}, got '
                                    f'{type(o.value).__name__}', at=at)
            if not _sid(o.value.id):
                raise OverrideError(f'replace of {path!r}: the new {kind} '
                                    'needs an id', at=at)
            if o.value.id != prior.id and any(
                    getattr(e, 'id', None) == o.value.id for e in items):
                raise OverrideError(f'replace renames to existing {kind} '
                                    f'{o.value.id!r}', at=at)
            result = dataclasses.replace(o.value, provenance=o.provenance)
            _check_element(kind, result, at)
            path = f'{loc.section}.{result.id}'
        else:
            result, keys = _merge_machine(kind, prior, o.value, at,
                                          o.provenance)
        items[loc.idx] = result
        touched[(kind, result.id)] = at
    return [_entry(index, o, path, kind, prior, prov, result, keys)]


def _apply_boot(boot_box: list, o: Override, index: int, at: str,
                touched: dict) -> list:
    """``replace``, ``merge`` or ``delete`` of the ``boot`` singleton."""
    prior = boot_box[0]
    kind, keys = 'boot', ()
    prov = prior.provenance if isinstance(prior.provenance,
                                          Provenance) else None
    touched.pop(('boot', 'boot'), None)
    if o.op == 'delete':
        if o.value is not None:
            raise OverrideError('delete takes no value', at=at)
        boot_box[0] = None
        result = None
    elif o.op == 'replace':
        if not isinstance(o.value, BootSpec):
            raise OverrideError(f'replace of a boot needs a BootSpec, got '
                                f'{type(o.value).__name__}', at=at)
        result = _stamp(o.value, o.provenance)
        _check_element('boot', result, at)
        boot_box[0] = result
        touched[('boot', 'boot')] = at
    else:
        result, keys = _merge_machine('boot', prior, o.value, at,
                                      o.provenance)
        boot_box[0] = result
        touched[('boot', 'boot')] = at
    return [_entry(index, o, 'boot', kind, prior, prov, result, keys)]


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
        elif k == 'clock_out':
            if not isinstance(v, Mapping):
                raise SchemaError(f'device {elem.id!r}: clock_out must map '
                                  'names to names', at=at)
            changes[k] = FrozenMap({**old, **v})
        elif k == 'links':
            if not isinstance(v, Mapping):
                raise SchemaError(f'device {elem.id!r}: links must map '
                                  'names to LinkRefs', at=at)
            links = {lk: _link_ref(lv) for lk, lv in old.items()}
            for lk, lv in v.items():
                if not _sid(lk):
                    raise SchemaError(f'device {elem.id!r}: a link name '
                                      'must be a non-empty str', at=at)
                if lv is None:
                    if lk not in links:
                        raise OverrideError(
                            f'links: {lk!r} is not declared on device '
                            f'{elem.id!r} (cannot delete it)', at=at)
                    del links[lk]
                    continue
                lv = _link_ref(lv)
                if not isinstance(lv, LinkRef):
                    raise SchemaError(
                        f'device {elem.id!r}: links[{lk!r}] must be a '
                        'LinkRef or "view:<id>"', at=at)
                links[lk] = lv
            changes[k] = FrozenMap(links)
        elif k in ('bus', 'bus_address'):
            changes[k] = v      # checked by _check_wiring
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
    new = dataclasses.replace(elem, **changes)
    if kind == 'device' and _WIRING.intersection(keys):
        _check_wiring(new, at)
    return new, keys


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
        changes['links'] = FrozenMap({k: _link_ref(v)
                                      for k, v in elem.links.items()})
        if elem.registers is not None:
            changes['registers'] = _stamp(elem.registers, prov)
    elif isinstance(elem, BootSpec):
        changes['images'] = tuple(
            dataclasses.replace(im, provenance=prov)
            if isinstance(im, FirmwareImage) else im
            for im in elem.images)
    elif isinstance(elem, RegisterBlock):
        changes['registers'] = tuple(_stamp(r, prov)
                                     for r in elem.registers)
    elif isinstance(elem, Register):
        changes['fields'] = tuple(_stamp(f, prov) for f in elem.fields)
    return dataclasses.replace(elem, **changes)


def _add(devices: list, machine_hooks: tuple, secs: Mapping,
         boot_box: list, o: Override, at: str) -> tuple:
    """Apply an ``add``; returns (kind, path, result)."""
    v, t = o.value, o.target
    if isinstance(v, BootSpec):
        if t != 'boot':
            raise OverrideError(f'add of a boot must target "boot", got '
                                f'{t!r}', at=at)
        if boot_box[0] is not None:
            raise OverrideError('boot already exists', at=at)
        new = _stamp(v, o.provenance)
        _check_element('boot', new, at)
        boot_box[0] = new
        return 'boot', 'boot', new
    sec = _section(v)
    if sec is not None:
        name, kind, _ = sec
        if not _sid(v.id):
            if kind == 'irq_link':
                raise OverrideError('add of an irq_link needs a non-empty id '
                                    '(an anonymous IRQ link cannot be '
                                    'addressed)', at=at)
            raise OverrideError(f'add of a {kind} needs a non-empty id',
                                at=at)
        if t != f'{name}.{v.id}':
            raise OverrideError(f'add of {kind} {v.id!r} must target '
                                f'{name}.{v.id}, got {t!r}', at=at)
        if any(getattr(e, 'id', None) == v.id for e in secs[name]):
            raise OverrideError(f'{kind} {v.id!r} already exists', at=at)
        new = _stamp(v, o.provenance)
        _check_element(kind, new, at)
        secs[name].append(new)
        return kind, t, new
    if isinstance(v, DeviceNode):
        if t != v.id:
            raise OverrideError(f'add of device {v.id!r} must target its id',
                                at=at)
        if any(d.id == t for d in devices):
            raise OverrideError(f'device {t!r} already exists', at=at)
        new = _stamp(v, o.provenance)
        _check_no_hash(new, at)
        _check_wiring(new, at)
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
        _check_no_hash(new, at)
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
        _check_no_hash(new, at)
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
        _check_no_hash(new, at)
        regs[loc.reg] = dataclasses.replace(reg, fields=tuple(sorted(
            reg.fields + (new,), key=lambda f: f.lsb)))
        _set_regs(devices, loc.dev, regs)
        dev = devices[loc.dev]
        return 'field', f'{dev.id}.{_qname(reg)}.{v.name}', new
    raise OverrideError(f'add needs a DeviceNode, Register, Field, Hook, '
                        f'ViewNode, SharedRAM, BootSpec, MemoryNode, '
                        f'BusNode, ClockNode, InterruptController, '
                        f'IRQLink or CanBusNode, got {type(v).__name__}',
                        at=at)


def _hook_path(devices: list, owner: int | None, hook: Any) -> str:
    """``node#HOOK`` for a hook of ``devices[owner]``, ``#HOOK`` else."""
    dev = '' if owner is None else devices[owner].id
    return f'{dev}#{getattr(hook, "id", "?")}'


def _hook_origin(devices: list, owner: int | None,
                 hook: Any) -> Provenance | None:
    """A hook's provenance, else its owning device's (None: machine)."""
    prov = getattr(hook, 'provenance', None)
    if isinstance(prov, Provenance):
        return prov
    return None if owner is None else devices[owner].provenance


def _all_hooks(machine_hooks: list, devices: list) -> list:
    """
    Every hook as (owner, position, hook), owner None for a machine
    hook: machine hooks in tuple order, then each device's in device and
    tuple order (the cascade order of the merge report).
    """
    out = [(None, k, h) for k, h in enumerate(machine_hooks)]
    for i, d in enumerate(devices):
        out += [(i, k, h) for k, h in enumerate(d.hooks)]
    return out


def _drop_hooks(machine_hooks: list, devices: list, victims: list) -> None:
    """Remove the (owner, position, hook) ``victims`` in place."""
    for owner in dict.fromkeys(v[0] for v in victims):
        gone = {k for o, k, _ in victims if o == owner}
        if owner is None:
            machine_hooks[:] = [h for k, h in enumerate(machine_hooks)
                                if k not in gone]
        else:
            dev = devices[owner]
            devices[owner] = dataclasses.replace(dev, hooks=tuple(
                h for k, h in enumerate(dev.hooks) if k not in gone))


def _find_hook(devices: list, machine_hooks: list, target: str,
               at: str) -> tuple:
    """
    The hook ``node#HOOK`` or ``#HOOK`` names, as (owner, position,
    hook); `OverrideError` when it names none or several.
    """
    name, _, hid = target.partition('#')
    if not hid:
        raise OverrideError(f'hook path {target!r} has no hook id after '
                            '"#"', at=at)
    if name:
        owners = [i for i, d in enumerate(devices) if d.id == name]
        if not owners:
            raise OverrideError(f'hook path {target!r} does not resolve: '
                                f'no device {name!r}', at=at)
        if len(owners) > 1:
            raise OverrideError(f'hook path {target!r} is ambiguous: '
                                f'{len(owners)} devices {name!r}', at=at)
        owner, pool = owners[0], devices[owners[0]].hooks
    else:
        owner, pool = None, machine_hooks
    hits = [k for k, h in enumerate(pool) if getattr(h, 'id', None) == hid]
    if not hits:
        raise OverrideError(f'hook path {target!r} does not resolve',
                            at=at)
    if len(hits) > 1:
        raise OverrideError(f'hook path {target!r} is ambiguous: '
                            f'{len(hits)} hooks {hid!r}', at=at)
    return owner, hits[0], pool[hits[0]]


def _inside(devices: list, loc: _Loc, target: Any) -> bool:
    """
    Whether the hook target ``target``, resolved now, names the element
    at ``loc`` or one inside it (any reading of an ambiguous target).
    """
    if not isinstance(target, str):
        return False
    for x in _locate(devices, target):
        if x.dev != loc.dev:
            continue
        if loc.kind == 'device':
            return True
        if x.kind == 'device' or x.reg != loc.reg:
            continue
        if loc.kind == 'register' or (x.kind == 'field' and
                                      x.fld == loc.fld):
            return True
    return False


def _entry(index: int, o: Override, path: str, kind: str, prior: Any,
           prov: Provenance | None, result: Any, keys: tuple = (),
           cascade: str | None = None) -> MergeEntry:
    return MergeEntry(index=index, target=o.target, path=path, op=o.op,
                      kind=kind, prior=prior,
                      prior_source=prov.source if prov else None,
                      prior_provenance=prov, result=result, keys=keys,
                      reason=o.reason, provenance=o.provenance,
                      cascade=cascade)


def _resolve_any(devices: list, secs: Mapping, boot: Any, target: str,
                 at: str) -> _Loc | _MLoc | _BootLoc:
    """
    The one device, register, field or machine-level element ``target``
    names; `OverrideError` when it names none or several.
    """
    locs = _mlocate(secs, target) + _locate(devices, target)
    if target == 'boot' and boot is not None:
        locs.append(_BootLoc())
    if not locs:
        raise OverrideError(f'target {target!r} does not resolve', at=at)
    if len(locs) > 1:
        paths = [('boot' if isinstance(x, _BootLoc) else
                  f'{x.section}.{target.partition(".")[2]}'
                  if isinstance(x, _MLoc) else _path(devices, x))
                 for x in locs]
        raise OverrideError(f'target {target!r} is ambiguous: {paths}',
                            at=at)
    return locs[0]


def _apply_one(devices: list, machine_hooks: list, secs: Mapping,
               boot_box: list, touched: dict, o: Override, index: int,
               at: str) -> list:
    """Apply one override; returns its `MergeEntry`s (module doc)."""
    keys = ()
    cascaded = []
    if o.op != 'add' and '#' in o.target:
        if o.op != 'delete':
            raise OverrideError(f'a hook ({o.target!r}) can only be deleted '
                                'by an override (or added to its device)',
                                at=at)
        if o.value is not None:
            raise OverrideError('delete takes no value', at=at)
        owner, k, hook = _find_hook(devices, machine_hooks, o.target, at)
        path = _hook_path(devices, owner, hook)
        prov = _hook_origin(devices, owner, hook)
        _drop_hooks(machine_hooks, devices, [(owner, k, hook)])
        return [_entry(index, o, path, 'hook', hook, prov, None)]
    if o.op == 'add':
        kind, path, result = _add(devices, machine_hooks, secs, boot_box, o,
                                  at)
        prior = prov = None
        if kind == 'boot':
            touched[('boot', 'boot')] = at
        elif kind not in ('register', 'field', 'hook'):
            touched[(kind, result.id)] = at
    else:
        loc = _resolve_any(devices, secs, boot_box[0], o.target, at)
        if isinstance(loc, _MLoc):
            return _apply_machine(secs, loc, o, index, at, touched)
        if isinstance(loc, _BootLoc):
            return _apply_boot(boot_box, o, index, at, touched)
        kind, path = loc.kind, _path(devices, loc)
        prior = _element(devices, loc)
        prov = _origin(devices, loc)
        if o.op == 'delete':
            if o.value is not None:
                raise OverrideError('delete takes no value', at=at)
            result = None
            victims = [
                (w, k, h) for w, k, h in _all_hooks(machine_hooks, devices)
                if (loc.kind == 'device' and w == loc.dev)
                or _inside(devices, loc, getattr(h, 'target', None))]
            cascaded = [_entry(index, o, _hook_path(devices, w, h), 'hook',
                               h, _hook_origin(devices, w, h), None,
                               cascade=path)
                        for w, k, h in victims]
            _drop_hooks(machine_hooks, devices, victims)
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
            _check_no_hash(result, at)
            if kind == 'device':
                result = dataclasses.replace(result, links=FrozenMap({
                    k: _link_ref(v) for k, v in result.links.items()}))
                _check_wiring(result, at)
        else:
            result, keys = _merge(kind, prior, o.value, at, o.provenance)
            result = dataclasses.replace(result, provenance=o.provenance)
            if 'fields' in keys:
                _check_no_hash(result, at)
        if result is not None and o.op == 'replace':
            path = _renamed(devices, loc, result)
        if kind == 'device':
            # a device's bus reference is checked when an override set it
            if o.op != 'merge':
                touched.pop(('device', prior.id), None)
            if (o.op == 'replace' or 'bus' in keys or
                    'links' in keys):
                touched[('device', result.id)] = at
        _store(devices, loc, result)
    return [_entry(index, o, path, kind, prior, prov, result, keys)] + \
        cascaded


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


_CAN_KEYS = frozenset({'bus', 'ifname', 'ensure_fd', 'error_frames'})


def _can_value(ctrl: str, value: Any, at: str) -> CanBusNode | None:
    """The `CanBusNode` one entry of `can_overrides` names, or None."""
    if value is None or isinstance(value, CanBusNode):
        return value
    if isinstance(value, str):
        if not valid_can_ifname(value):
            raise OverrideError(f'can[{ctrl!r}]: {value!r} is not a network '
                                'interface name', at=at)
        bus = f'can-{value}'
        if not _OBJECT_ID.match(bus):
            raise OverrideError(
                f'can[{ctrl!r}]: no bus id derives from interface '
                f'{value!r}; name the bus: {{"bus": ..., "ifname": '
                f'{value!r}}}', at=at)
        return CanBusNode(bus, CanHostSpec(value))
    if not isinstance(value, Mapping):
        raise OverrideError(f'can[{ctrl!r}]: a value is an interface name, '
                            'a mapping, a CanBusNode or None, not '
                            f'{type(value).__name__}', at=at)
    bad = sorted(set(value) - _CAN_KEYS)
    if bad or 'bus' not in value:
        raise OverrideError(f'can[{ctrl!r}]: a mapping has "bus" and '
                            f'optionally {sorted(_CAN_KEYS - {"bus"})}'
                            f'{"; unknown " + str(bad) if bad else ""}',
                            at=at)
    host = None
    if 'ifname' in value:
        host = CanHostSpec(value['ifname'],
                           ensure_fd=value.get('ensure_fd', False),
                           error_frames=value.get('error_frames', False))
    elif 'ensure_fd' in value or 'error_frames' in value:
        raise OverrideError(f'can[{ctrl!r}]: ensure_fd and error_frames '
                            'go with an ifname', at=at)
    return CanBusNode(value['bus'], host)


def can_overrides(machine: MachineIR, can: Mapping | None, *,
                  link: str = 'canbus',
                  provenance: Provenance | None = None) -> tuple:
    """
    The overrides that wire CAN controllers to CAN buses (D77 O12, the
    spawn overrides ``can={'fdcan1': 'vcan0'}``); pass them as
    ``prepare(machine, extra=...)``.  ``can`` maps the id of a
    controller device of ``machine`` (declared, or added by its
    overrides) to:

    - a str, a host SocketCAN interface name: the controller joins the
      bus ``can-<ifname>``, bridged to that interface (a `CanBusNode`
      with a `CanHostSpec`); every controller given the same interface
      shares the one bus and bridge;
    - a mapping ``{"bus": id}``, optionally with ``"ifname"``,
      ``"ensure_fd"`` and ``"error_frames"`` (the `CanHostSpec`): the
      bus ``id``, internal without ``ifname``; controllers given the same
      bus id share it (two controllers on one internal bus:
      ``{"fdcan1": {"bus": "can0"}, "fdcan2": {"bus": "can0"}}``);
    - a `CanBusNode`: that bus;
    - None: the controller is left unconnected (its declared link is
      removed).

    The str, mapping and None forms are JSON values, for
    ``Machine.spawn(build_args=...)``.  A bus the machine declares
    already (``MachineIR.can_buses``) is linked as it is: naming it with
    a different host is `OverrideError`, as are an unknown controller, a
    bad value and one new bus given two different hosts.  The link
    property is ``link`` (``canbus``, the QOM link of QEMU's CAN
    controllers).  Each new bus is one ``add`` of ``can_buses.<id>``,
    each controller one device ``merge`` of ``links``.  Pure Python.
    """
    if not isinstance(machine, MachineIR):
        raise TypeError(f'not a MachineIR: {type(machine).__name__}')
    if can is None:
        return ()
    if not isinstance(can, Mapping):
        raise OverrideError('can must map controller ids to CAN buses',
                            at='can')
    if not _sid(link):
        raise OverrideError('link must be a non-empty property name',
                            at='can')
    prov = provenance or Provenance('override', machine.name,
                                    'can_overrides')
    devices = {d.id: d for d in machine.devices}
    for o in machine.overrides:
        if o.op == 'add' and isinstance(o.value, DeviceNode):
            devices.setdefault(o.value.id, o.value)
    declared = {b.id: b for b in machine.can_buses}
    added: dict = {}
    out_buses, out_links = [], []
    for ctrl, value in can.items():
        at = f'can.{ctrl}'
        if ctrl not in devices:
            raise OverrideError(f'can: {ctrl!r} is not a device of the '
                                'machine', at=at)
        node = _can_value(ctrl, value, at)
        if node is None:
            if link in devices[ctrl].links:
                out_links.append(Override(
                    ctrl, 'merge', {'links': {link: None}},
                    f'D77 O12: {ctrl} unconnected', prov))
            continue
        problem = can_bus_problem(node)
        if problem is not None:
            raise OverrideError(f'can[{ctrl!r}]: {problem}', at=at)
        if node.id in declared:
            if node.host not in (None, declared[node.id].host):
                raise OverrideError(f'can[{ctrl!r}]: bus {node.id!r} is '
                                    'declared with another host', at=at)
        elif node.id in added:
            if added[node.id].host != node.host:
                raise OverrideError(f'can[{ctrl!r}]: bus {node.id!r} is '
                                    'given two different hosts', at=at)
        else:
            added[node.id] = node
            out_buses.append(Override(
                f'can_buses.{node.id}', 'add', node,
                f'D77 O12: CAN bus {node.id}', prov))
        out_links.append(Override(
            ctrl, 'merge', {'links': {link: LinkRef(can_bus=node.id)}},
            f'D77 O12: {ctrl} on CAN bus {node.id}', prov))
    return tuple(out_buses + out_links)


def apply_overrides(machine: MachineIR, extra: tuple = (), *,
                    mismatches: tuple = ()) -> OverrideResult:
    """
    Apply ``machine.overrides + extra`` in order; see the module doc.

    ``mismatches`` are the importer's `SourceMismatch`es; each must be
    resolved by an explicit `SourceSelection` override, else
    `ImportMismatchError`.  Raises `OverrideError` on the first bad
    override, `SchemaError` for a bad value of a ``qemu:D38`` target and
    `UnknownReferenceError` for an unresolved reference it introduced
    (module doc); ``machine`` is never changed.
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
        entries[n] = [MergeEntry(
            index=n, target=o.target,
            path=f'{o.target}#{sel.mismatch.attribute}', op=o.op,
            kind='selection', prior=sel.mismatch.candidates,
            prior_source=None, prior_provenance=None, result=sel.value,
            keys=(sel.mismatch.attribute,), reason=o.reason,
            provenance=o.provenance)]
    machine_hooks = list(machine.hooks)
    secs = {name: list(getattr(machine, name)) for name, _, _ in _SECTIONS}
    boot_box = [machine.boot]
    touched = {}
    for n, o, at in plain:
        entries[n] = _apply_one(devices, machine_hooks, secs, boot_box,
                                touched, o, n, at)
    _check_refs(secs, devices, touched, boot_box[0])
    devices = [dataclasses.replace(
        d, links=FrozenMap({k: _link_ref(v)
                            for k, v in d.links.items()}))
        if d.links else d for d in devices]
    ordered = [e for n in sorted(entries) for e in entries[n]]
    final = []
    for i, e in enumerate(ordered):
        # a hook path and a selection path share the "node#name" form
        later = any((x.path, x.kind) == (e.path, e.kind)
                    for x in ordered[i + 1:])
        final.append(dataclasses.replace(e, superseded=later))
    out = dataclasses.replace(
        machine, devices=tuple(devices), hooks=tuple(machine_hooks),
        boot=boot_box[0], overrides=(),
        **{name: tuple(items) for name, items in secs.items()})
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
    if (hook.phase == 'construct') != (hook.mode == 'construct'):
        # qemu:D43: one construct(ctx) call per construction hook; the
        # runtime modes are for runtime hooks only
        raise UnsupportedHookError(
            f'a {hook.phase} hook cannot have mode {hook.mode!r}: a '
            'construct-phase hook has mode "construct", a runtime hook '
            f'one of {_RUNTIME_MODES}', at=at)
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
    path, so a non-native rule on them is allowed.  ``diagnostics``
    holds one ``REG-UNMODELLED`` `Diagnostic` per field (or uncovered
    remainder) with a non-native rule no ``replace`` hook covers; the
    register is unmodelled when there is any (D40 B, module doc).
    """

    __slots__ = ('reg', 'path', 'nbytes', 'wmask', 'ro', 'wo', 'w1c',
                 'cor', 'hooks', 'diagnostics')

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
        diags = []
        for el, m, at in units:
            if None in replaced or (el is not reg and el.name in replaced):
                continue
            bad = []
            if el.access not in _NATIVE_ACCESS:
                bad.append(f'access {el.access.value}')
            if el.on_write not in _NATIVE_WRITE:
                bad.append(f'write action {el.on_write.value}')
            if el.on_read not in _NATIVE_READ:
                bad.append(f'read action {el.on_read.value}')
            if bad:
                what = 'bits' if el is reg else 'field'
                diags.append(Diagnostic(
                    'warning', 'REG-UNMODELLED', at,
                    f'{at}: {", ".join(bad)} has no Register API mask and '
                    f'no replace hook covers the {what}: register '
                    f'{self.path} is not modelled (reads 0, writes '
                    'ignored)'))
                continue
            self.ro |= m if el.access == Access.RO else 0
            self.wo |= m if el.access == Access.WO else 0
            self.w1c |= m if el.on_write == WriteAction.W1C else 0
            self.cor |= m if el.on_read == ReadAction.CLEAR else 0
        self.diagnostics = tuple(diags)
        self.hooks = None

    @property
    def modelled(self) -> bool:
        """False when a non-native rule leaves the register unmodelled."""
        return not self.diagnostics


def _block_regs(blk: RegisterBlock, device: str,
                replaced: frozenset = frozenset()) -> list:
    """
    The `_Reg` views of ``blk``'s registers, sorted by offset: overlap
    is `RegisterConflictError` (the whole block); a non-native rule not
    covered by a ``replace`` hook (``replaced``: (register, field) keys)
    leaves its register unmodelled with a ``REG-UNMODELLED`` diagnostic
    (`_Reg.diagnostics`, D40 B).  The one rule set of
    `RegisterDispatcher` and `register_rules` (the C register block,
    U257).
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


@dataclass(frozen=True)
class RegisterRules(FrozenValue):
    """
    The Register API view of a block (D40 B): ``masks``, the
    `RegisterMasks` of its modelled registers sorted by offset, and
    ``diagnostics``, one ``REG-UNMODELLED`` `Diagnostic` per field or
    register remainder whose rule has no mask (in register offset
    order); its register is left out of ``masks``.  ``unmodelled`` are
    the canonical paths of those registers, in offset order.
    """

    masks: tuple[RegisterMasks, ...]
    diagnostics: tuple[Diagnostic, ...] = ()
    unmodelled: tuple[str, ...] = ()


def register_rules(block: RegisterBlock, device: str | None = None, *,
                   replaced: frozenset = frozenset()) -> RegisterRules:
    """
    The `RegisterRules` of ``block`` (``device`` defaults to
    ``block.peripheral``) by the rules of `RegisterDispatcher`:
    `RegisterConflictError` for an overlap (the whole block fails); a
    register with an access or action that has no Register API mask is
    left out of the masks with a per-register/field ``REG-UNMODELLED``
    diagnostic, so the C block answers it as an uncovered access (D3,
    OC2), exactly as the dispatcher does.  ``replaced`` holds the
    (register, field) keys of the ``replace`` hooks (`replace_keys`,
    U266): their bits get no mask and may carry a non-native rule, as
    in the dispatcher; empty without hooks.
    """
    if not isinstance(block, RegisterBlock):
        raise TypeError('block must be a pyqemu.ir.RegisterBlock')
    dev = block.peripheral if device is None else device
    regs = _block_regs(block, dev, replaced)
    return RegisterRules(
        tuple(RegisterMasks(_qname(x.reg), x.path, x.reg.offset,
                            x.reg.width, x.reg.reset & x.wmask, x.ro, x.wo,
                            x.w1c, x.cor)
              for x in regs if x.modelled),
        tuple(d for x in regs for d in x.diagnostics),
        tuple(x.path for x in regs if not x.modelled))


def register_masks(block: RegisterBlock, device: str | None = None, *,
                   replaced: frozenset = frozenset()
                   ) -> tuple[RegisterMasks, ...]:
    """
    ``register_rules(block, device, replaced=replaced).masks``: the
    `RegisterMasks` of the modelled registers only.  An unmodelled
    register is left out without an error (D40 B); use `register_rules`
    for its diagnostics.
    """
    return register_rules(block, device, replaced=replaced).masks


def unbound_hooks(bindings, unmodelled) -> tuple[Diagnostic, ...]:
    """
    One ``REG-HOOK-UNBOUND`` warning per runtime register/field hook
    among the `HookBinding`s ``bindings`` whose register path is in
    ``unmodelled`` (`RegisterRules.unmodelled`), in binding order: the
    hook is not bound and never runs (D40 B, module doc).
    """
    out = []
    for b in bindings:
        if b.hook.phase != 'runtime' or b.register is None:
            continue
        rpath = f'{b.device}.{_REGS}{b.register}'
        if rpath in unmodelled:
            out.append(Diagnostic(
                'warning', 'REG-HOOK-UNBOUND', b.path,
                f'{b.path}: {b.hook.mode} hook {b.hook.id!r} is not bound: '
                f'register {rpath} is not modelled'))
    return tuple(out)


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
    ``diagnostics`` are the construction diagnostics of the block
    (``REG-UNMODELLED``, then ``REG-HOOK-UNBOUND``; D40 B, module doc).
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
        unmodelled = frozenset(x.path for x in self._regs if not x.modelled)
        self._diagnostics = tuple(
            d for x in self._regs for d in x.diagnostics) + \
            unbound_hooks(bindings, unmodelled)
        self._state = {}
        for b in bindings:
            entry = by_name[b.register]
            if not entry.modelled:
                continue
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
        self._values = {x.path: x.reg.reset & x.wmask for x in self._regs
                        if x.modelled}
        for k in self._state:
            self._state[k] = {}

    @property
    def diagnostics(self) -> tuple[Diagnostic, ...]:
        """The construction diagnostics (D40 B; empty: all modelled)."""
        return self._diagnostics

    def peek(self, register: str) -> int:
        """
        The stored value of the register named (qualified) ``register``;
        `KeyError` for an unknown or unmodelled one (it stores nothing).
        """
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

    @staticmethod
    def _unmodelled(x: _Reg, offset: int, size: int,
                    write: bool) -> AccessResult:
        """
        An access to an unmodelled register (D40 B): the C block's
        uncovered case - reads 0, the write is ignored, ``MEMTX_OK`` -
        with a ``REG-UNMODELLED`` warning at the register path.
        """
        what = 'write' if write else 'read'
        units = ', '.join(d.at for d in x.diagnostics)
        return AccessResult(0, MEMTX_OK, diagnostic=Diagnostic(
            'warning', 'REG-UNMODELLED', x.path,
            f'{what} of {size} bytes at {offset:#x}: {x.path} is not '
            f'modelled ({units}); reads 0, writes ignored'))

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
        if not x.modelled:
            return self._unmodelled(x, offset, size, data is not None)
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
