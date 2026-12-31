# SPDX-License-Identifier: GPL-2.0-or-later
"""
pyqemu.ir: the normalized machine IR value types (U21, U262; D3, D18).

The frozen value types and the error taxonomy of the normalized machine
IR, .agents/knowledge/patterns/machine-definition-schema.md section 2.
D18 makes this IR the contract of a machine definition: DTS and SVD are
importers into it (U22), overrides and hooks are applied to it (U23),
and the IR-built machine is constructed from it (U24).  Pure Python:
importing this module imports no extension and no QEMU code.

This module only declares the shapes.  It does not validate them: the
cross-reference, range, overlap and register rules of section 2 belong
to the validation pass, and the SVD/DTS importers raise the import
errors.  Construction checks only what immutability needs:

- every value is a ``@dataclass(frozen=True)`` (assigning a field raises
  `dataclasses.FrozenInstanceError`) or an `enum.Enum`;
- every container is frozen recursively when the value is built: a
  list or tuple becomes a tuple, any `collections.abc.Mapping` a
  `FrozenMap` (a private copy, so a caller's dict is never shared, with
  no mutating method), at every nesting level of a tuple field, a
  mapping field and ``Override.value``;
- a leaf must be immutable: None, bool, int, float, complex, str,
  bytes, an `enum.Enum` member, a frozenset of such leaves or a frozen
  dataclass.  A tuple field given anything but a list or tuple, a
  mapping field given a non-mapping, and any other leaf (a set, a
  bytearray, a mutable object) raise `SchemaError`.

Which values a mapping may hold is not checked here: the scalar-value
rule of ``props``, ``init`` and ``config`` (int, bool or str, section
2.2 and 2.5) and every Literal, range and reference rule are the
validation contract of U22/U23.  Only the containers are frozen.

One exception: the OC8 source-selection values `SourceSelection` and
`SourceMismatch` (section 2.5, moved here from `pyqemu.overrides` by
``qemu:D40`` option B; `pyqemu.overrides` re-exports the same classes)
check their own shape when built, because an importer and an override
file build them directly: a selection must name its source explicitly
(`OverrideError`), and a mismatch needs two or more import candidates
(`ImportMismatchError`).  `pyqemu.overrides.apply_overrides` resolves
them.

Values are hashable when their contents are.  There is no module or
class level mutable state (D1, OC11): alias tables and catalogues built
from these types are read-only data, and per-machine state lives in QOM
objects and Python peripherals.

Every error of section 2.7 is a direct subclass of `IRError` (not
``pyqemu.MachineError``, which is the subprocess coordinator's), which
carries an optional ``at`` locator.  Section 2.7 defines no parent
relationship among them, so none is implied: catch `IRError` for any
of them, or the exact class.

A `build(m)` failure caused by any of them is reported as the
high-level API's ``ConstructionError`` (section 2.7).
"""

import dataclasses
import enum
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

__all__ = (
    # errors
    'IRError', 'SchemaError', 'DuplicateNameError', 'UnknownReferenceError',
    'AddressOverlapError', 'RegisterSchemaError', 'RegisterConflictError',
    'NormalizeError', 'AliasLookupError', 'OverrideError',
    'UnsupportedHookError', 'ImportMismatchError',
    'SvdSchemaError', 'UnsupportedSvdFeature', 'DtsCompileError',
    'ProvenanceError',
    # helpers
    'FrozenMap', 'FrozenValue', 'Diagnostic',
    # 2.1
    'Provenance', 'SourceRef', 'FirmwareImage', 'DirectBoot',
    'BootSpec', 'MachineIR',
    # 2.2
    'ViewNode', 'SharedRAM', 'MemoryNode', 'LinkRef', 'BusNode',
    'MMIOMapping', 'DeviceNode', 'CanHostSpec', 'CanBusNode',
    'valid_can_ifname', 'LINK_KINDS',
    'NetdevSpec', 'NETDEV_KINDS', 'NETDEV_OPTIONS', 'NETDEV_REQUIRED',
    'NETDEV_SLIRP', 'netdev_problem', 'netdev_json',
    # 2.3
    'ClockNode', 'ClockRef', 'InterruptController', 'IRQRef', 'IRQLink',
    'IRQOutput', 'IRQInput', 'PortDecl',
    # 2.4
    'Access', 'WriteAction', 'ReadAction', 'AddressBlock', 'EnumValue',
    'EnumSet', 'WriteConstraint', 'Field', 'Register', 'RegisterBlock',
    # 2.5
    'Override', 'PythonImpl', 'Hook', 'SourceSelection', 'SourceMismatch',
    # 2.6
    'PropExpr', 'MMIOMapper', 'IRQMapper', 'ClockMapper', 'AliasEntry',
)


# Errors (section 2.7)

class IRError(Exception):
    """
    Base of the machine IR errors.

    ``at`` is an optional locator: a DTS path or label, an SVD XML path,
    an override locator or an IR path.
    """

    def __init__(self, message: str, *, at: str | None = None):
        super().__init__(message)
        self.at = at


class SchemaError(IRError):
    """Wrong type, missing required field, bad range or arithmetic wrap."""


class DuplicateNameError(IRError):
    """A duplicate id or name in one namespace."""


class UnknownReferenceError(IRError):
    """An unresolved device/bus/clock/IRQ/register/alias reference."""


class AddressOverlapError(IRError):
    """Overlapping memory or MMIO mappings at equal priority."""


class NormalizeError(IRError):
    """Unresolved ``derived_from``, a cycle or a missing ``dim_increment``."""


class RegisterSchemaError(IRError):
    """Missing resolved reset/reset_mask or illegal field/action mix."""


class RegisterConflictError(IRError):
    """Overlapping register byte ranges in a normal-form block."""


class AliasLookupError(IRError):
    """Unknown ``compatible``, unresolved or ambiguous alias match."""


class OverrideError(IRError):
    """Bad override target/op, merge conflict, duplicate add, bad delete."""


class UnsupportedHookError(IRError):
    """An unsupported hook target or mode, or a shape v0 does not lower."""


class ImportMismatchError(IRError):
    """DTS/SVD/alias base, size, IRQ or name mismatch."""


class SvdSchemaError(IRError):
    """A malformed or unsupported SVD structure."""


class UnsupportedSvdFeature(IRError):
    """An SVD structure or semantic feature outside the accepted subset."""


class DtsCompileError(IRError):
    """Malformed DTS input, ``cpp``/``dtc`` failure or an invalid FDT."""


class ProvenanceError(IRError):
    """Missing or mismatched input hash or licence metadata."""


# Immutability helpers

class FrozenMap(Mapping):
    """
    An immutable mapping: a private copy of the mapping it is built from.

    Its values are frozen recursively (lists to tuples, mappings to
    FrozenMap); a mutable leaf raises `SchemaError`.

    It has no mutating method; it is hashable when its values are, and
    compares equal to any mapping with the same items.
    """

    __slots__ = ('_data',)

    def __init__(self, data: Mapping | None = None):
        if data is None:
            data = {}
        if not isinstance(data, Mapping):
            raise SchemaError(f'expected a mapping, got {type(data).__name__}')
        object.__setattr__(self, '_data', {
            k: _deep_freeze(v, f'FrozenMap[{k!r}]') for k, v in data.items()})

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError(f"'{type(self).__name__}' object is immutable")

    def __getitem__(self, key: Any) -> Any:
        return self._data[key]

    def __iter__(self) -> Iterator:
        return iter(self._data)

    def __len__(self) -> int:
        return len(self._data)

    def __hash__(self) -> int:
        return hash(frozenset(self._data.items()))

    def __repr__(self) -> str:
        return f'{type(self).__name__}({self._data!r})'

    def __reduce__(self) -> tuple:
        return (type(self), (dict(self._data),))


_LEAVES = (type(None), bool, int, float, complex, str, bytes, enum.Enum)


def _deep_freeze(value: Any, where: str) -> Any:
    """
    Return ``value`` with every container frozen, recursively.

    A list or tuple becomes a tuple, a mapping a `FrozenMap`; a leaf must
    be immutable (see the module docstring), else `SchemaError`.
    """
    if isinstance(value, _LEAVES) or isinstance(value, FrozenMap):
        return value
    if isinstance(value, (list, tuple)):
        return tuple(_deep_freeze(v, where) for v in value)
    if isinstance(value, Mapping):
        return FrozenMap(value)
    if isinstance(value, frozenset):
        for v in value:
            _deep_freeze(v, where)
        return value
    if dataclasses.is_dataclass(value) and not isinstance(value, type) \
            and type(value).__dataclass_params__.frozen:
        return value
    raise SchemaError(f'{where}: {type(value).__name__} is not an immutable '
                      'IR value')


def _freeze(obj: Any) -> None:
    """
    Freeze the container fields of a frozen dataclass instance.

    A field whose annotation is a ``tuple[...]`` gets a tuple (a list is
    copied), one whose annotation is a ``Mapping[...]`` a `FrozenMap`,
    both frozen recursively by `_deep_freeze`.
    """
    for f in dataclasses.fields(obj):
        value = getattr(obj, f.name)
        where = f'{type(obj).__name__}.{f.name}'
        kind = getattr(f.type, '__origin__', f.type)
        if kind is tuple:
            if not isinstance(value, (list, tuple)):
                raise SchemaError(f'{where}: expected a tuple, got '
                                  f'{type(value).__name__}')
        elif kind is Mapping:
            if not isinstance(value, Mapping):
                raise SchemaError(f'{where}: expected a mapping, got '
                                  f'{type(value).__name__}')
        else:
            continue
        object.__setattr__(obj, f.name, _deep_freeze(value, where))


class _Frozen:
    """Mixin: run `_freeze` after the dataclass __init__."""

    __slots__ = ()

    def __post_init__(self) -> None:
        _freeze(self)


class FrozenValue(_Frozen):
    """
    Public base of frozen dataclasses built on the IR (e.g. `pyqemu.svd`).

    Subclass it with ``@dataclass(frozen=True)``: after ``__init__`` its
    tuple fields become tuples and its ``Mapping`` fields `FrozenMap`s,
    frozen recursively, and a mutable leaf raises `SchemaError`, exactly
    as for the IR value types of this module.
    """

    __slots__ = ()


def _map() -> Any:
    return field(default_factory=FrozenMap)


Scalar = int | bool | str
SourceKind = Literal['ir', 'dts', 'svd', 'firmware', 'alias', 'override',
                     'unimp']
Impl = Literal['qom', 'python', 'svd_stub', 'unimp']


@dataclass(frozen=True)
class Diagnostic(_Frozen):
    """
    A warning or error of validation or import (section 2.7).

    ``severity`` is ``"warning"`` or ``"error"``; ``code`` is a stable
    diagnostic code; ``at`` a locator as in `IRError`.
    """

    severity: Literal['warning', 'error']
    code: str
    at: str
    message: str


# 2.1 Top-level value

@dataclass(frozen=True)
class Provenance(_Frozen):
    """
    Where an IR element came from (D22).

    ``source`` is a `SourceKind`; ``source_id`` names the input (for
    ``dts``, ``svd`` and ``firmware`` the catalogue entry id) and
    ``location`` the place in it.  ``catalog_sha256`` is the verified
    catalogue pin: the input's sha256 for ``dts``/``svd``, the pinned
    archive member's sha256 for ``firmware`` (D22 U399; see
    `pyqemu.catalogue.ResolvedMember.provenance`).
    """

    source: SourceKind
    source_id: str
    location: str
    catalog_sha256: str | None = None


@dataclass(frozen=True)
class SourceRef(_Frozen):
    """A DTS/SVD/overlay input resolved through the catalogue."""

    catalog_id: str
    kind: Literal['dts', 'svd', 'overlay']


@dataclass(frozen=True)
class FirmwareImage(_Frozen):
    """
    A construction-time firmware load (section 2.1).

    ``path`` is a host path checked before construction; ``cpu`` an
    optional CPU id.  ``load_address`` is required for ``raw`` and
    forbidden for ``elf`` (checked by the validation pass).  ``view``
    names the view the image is loaded into (D68); ``None`` is the
    machine's default address space.  For a ``raw`` image ``offset`` is
    the byte offset in the file to load from (default 0); for an
    ``elf`` image ``load_address_offset`` is added to every ELF load
    address (D68).  The optional fields are keyword-only, so the
    positional fields are the required ones in section 2.1 order:
    path, format, provenance.
    """

    path: str
    format: Literal['elf', 'raw']
    cpu: str | None = field(default=None, kw_only=True)
    load_address: int | None = field(default=None, kw_only=True)
    provenance: Provenance
    view: str | None = field(default=None, kw_only=True)
    offset: int = field(default=0, kw_only=True)
    load_address_offset: int = field(default=0, kw_only=True)


@dataclass(frozen=True)
class DirectBoot(_Frozen):
    """Direct boot inputs (D69; section 2.1)."""

    kernel: str
    initrd: str | None = None
    dtb: str | SourceRef | None = None
    cmdline: str | None = None
    secure_boot: bool = False
    psci_conduit: Literal['disabled', 'smc', 'hvc'] | None = None


@dataclass(frozen=True)
class BootSpec(_Frozen):
    """
    The machine boot specification (section 2.1; D69).

    ``mode`` is ``firmware`` (load ``images`` and start) or ``direct``
    (load ``direct``'s kernel/initrd/dtb and set the entry CPU's reset
    registers).  The schema is pure Python; lowering is W5.
    """

    mode: Literal['firmware', 'direct']
    entry_cpu: str | None = None
    images: tuple[FirmwareImage, ...] = ()
    direct: DirectBoot | None = None
    provenance: Provenance | None = None


# 2.4 Register blocks, registers and fields

class Access(enum.Enum):
    """The access of a register or field."""

    RO = 'ro'
    WO = 'wo'
    RW = 'rw'
    WRITE_ONCE = 'write_once'
    RW_ONCE = 'rw_once'


class WriteAction(enum.Enum):
    """The side effect of a write (SVD modifiedWriteValues)."""

    MODIFY = 'modify'
    W1C = 'one_to_clear'
    W1S = 'one_to_set'
    W1T = 'one_to_toggle'
    Z0C = 'zero_to_clear'
    Z0S = 'zero_to_set'
    Z0T = 'zero_to_toggle'
    CLEAR = 'clear'
    SET = 'set'


class ReadAction(enum.Enum):
    """The side effect of a read (SVD readAction)."""

    READ = 'read'
    CLEAR = 'clear'
    SET = 'set'
    MODIFY = 'modify'
    MODIFY_EXTERNAL = 'modify_external'


@dataclass(frozen=True)
class AddressBlock(_Frozen):
    """An SVD address block of a peripheral."""

    base: int
    size: int
    usage: Literal['registers', 'buffer', 'reserved'] = 'registers'


@dataclass(frozen=True)
class EnumValue(_Frozen):
    """One enumerated value; ``value`` is None only for a default."""

    name: str
    value: int | None
    description: str | None = None
    is_default: bool = False


@dataclass(frozen=True)
class EnumSet(_Frozen):
    """A set of enumerated values (metadata, not enforced)."""

    name: str
    values: tuple[EnumValue, ...]
    usage: Literal['read', 'write', 'read-write'] = 'read-write'


@dataclass(frozen=True)
class WriteConstraint(_Frozen):
    """An SVD write constraint (metadata unless a hook enforces it)."""

    kind: Literal['write_as_read', 'use_enumerated_values', 'range']
    minimum: int | None = None
    maximum: int | None = None


@dataclass(frozen=True)
class Field(_Frozen):
    """A register field; ``dim_increment`` is in bits."""

    name: str
    lsb: int
    width: int
    access: Access
    on_read: ReadAction = ReadAction.READ
    on_write: WriteAction = WriteAction.MODIFY
    enum: EnumSet | None = None
    write_constraint: WriteConstraint | None = None
    dim: int | None = None
    dim_increment: int | None = None
    provenance: Provenance | None = None


@dataclass(frozen=True)
class Register(_Frozen):
    """A register; ``width`` in bits, ``dim_increment`` in bytes."""

    name: str
    offset: int
    width: int
    access: Access
    reset: int
    reset_mask: int
    fields: tuple[Field, ...] = ()
    on_read: ReadAction = ReadAction.READ
    on_write: WriteAction = WriteAction.MODIFY
    dim: int | None = None
    dim_increment: int | None = None
    cluster_path: tuple[str, ...] = ()
    array_index: tuple[int, ...] = ()
    derived_from: str | None = None
    provenance: Provenance | None = None


@dataclass(frozen=True)
class RegisterBlock(_Frozen):
    """The register block of one peripheral (``peripheral`` a device id)."""

    id: str
    peripheral: str
    endian: Literal['little', 'big']
    width: int
    address_blocks: tuple[AddressBlock, ...] = ()
    registers: tuple[Register, ...] = ()
    provenance: Provenance | None = None


# 2.5 Overrides, hooks and Python implementations

@dataclass(frozen=True)
class Override(_Frozen):
    """An explicit change to the IR, applied in tuple order (section 4)."""

    target: str
    op: Literal['replace', 'merge', 'delete', 'add']
    value: Any
    reason: str
    provenance: Provenance

    def __post_init__(self) -> None:
        super().__post_init__()
        object.__setattr__(self, 'value',
                           _deep_freeze(self.value, 'Override.value'))


@dataclass(frozen=True)
class PythonImpl(_Frozen):
    """A Python peripheral class, ``"module:ClassName"``."""

    class_ref: str
    init: Mapping[str, Scalar | None] = _map()


@dataclass(frozen=True)
class Hook(_Frozen):
    """
    A construction-time or runtime hook (section 2.5, OC6-B).

    A ``phase="construct"`` hook has ``mode="construct"``: one call of
    its callable during ``build(m)`` (``qemu:D43``;
    `pyqemu.construct`).  A ``phase="runtime"`` hook has ``mode``
    ``replace``, ``before``, ``after`` or ``observe``.
    """

    id: str
    phase: Literal['construct', 'runtime']
    target: str
    callable: str
    mode: Literal['construct', 'replace', 'before', 'after', 'observe']
    config: Mapping[str, Scalar] = _map()
    provenance: Provenance | None = None


_SELECT_SOURCES = ('dts', 'svd', 'alias', 'override')
_IMPORT_SOURCES = _SELECT_SOURCES[:3]


@dataclass(frozen=True)
class SourceSelection(_Frozen):
    """
    The ``value`` of an override that resolves a `SourceMismatch` (OC8,
    section 4.3; D40).

    ``source`` names the winning source explicitly (``dts``, ``svd``,
    ``alias`` or ``override``), else `OverrideError`; ``value`` is
    required for, and only allowed with, ``source="override"`` (else
    `OverrideError`) and is frozen recursively, as ``Override.value``.
    """

    attribute: str
    source: Literal['dts', 'svd', 'alias', 'override']
    value: Any = None

    def __post_init__(self) -> None:
        super().__post_init__()
        if self.source not in _SELECT_SOURCES:
            raise OverrideError(f'source selection needs an explicit source '
                                f'{_SELECT_SOURCES}, got {self.source!r}')
        if (self.value is not None) != (self.source == 'override'):
            raise OverrideError('a source selection carries a value only '
                                'for source="override"')
        object.__setattr__(self, 'value',
                           _deep_freeze(self.value, 'SourceSelection.value'))


@dataclass(frozen=True)
class SourceMismatch(_Frozen):
    """
    An importer's irreconcilable disagreement on ``target``.``attribute``
    (OC8, section 4.3; D40).

    ``candidates`` maps two or more of ``dts``/``svd``/``alias`` to that
    source's value (a `FrozenMap`), else `ImportMismatchError`; ``at``
    locates the disagreement in the input.
    """

    target: str
    attribute: str
    candidates: Mapping[str, Any]
    at: str | None = None

    def __post_init__(self) -> None:
        super().__post_init__()
        bad = [k for k in self.candidates if k not in _IMPORT_SOURCES]
        if bad or len(self.candidates) < 2:
            raise ImportMismatchError(
                f'a mismatch needs two or more candidates among '
                f'{_IMPORT_SOURCES}, got {sorted(self.candidates)}',
                at=self.at)


# 2.3 Clocks, interrupts and ports

@dataclass(frozen=True)
class ClockNode(_Frozen):
    """A source clock (``hz``) or one derived from ``source``."""

    id: str
    kind: Literal['source', 'derived']
    hz: int | None = None
    source: str | None = None
    period_mul: int = 1
    period_div: int = 1
    provenance: Provenance | None = None


@dataclass(frozen=True)
class ClockRef(_Frozen):
    """A clock node id, or a device id and its output clock name."""

    clock: str | None = None
    device: str | None = None
    output: str | None = None


@dataclass(frozen=True)
class InterruptController(_Frozen):
    """The input lines of an interrupt controller device."""

    id: str
    device: str
    num_lines: int
    line_names: tuple[str, ...] = ()
    provenance: Provenance | None = None


@dataclass(frozen=True)
class IRQRef(_Frozen):
    """A numbered or named IRQ/GPIO line of a device."""

    device: str
    line: int | str
    kind: Literal['irq', 'gpio'] = 'irq'


@dataclass(frozen=True)
class IRQLink(_Frozen):
    """
    A wire from a device output line to an input line.  With ``invert``
    the target sees the source's level inverted (QEMU's
    ``qemu_irq_invert``): a board's active-low line, such as a
    card-detect switch with a pull-up.  The target is raised when the
    link is made, but nothing re-drives it on its own: a target that
    clears its input state in its reset (a GPIO port's hold phase) sees
    the inverted level again only once the source sets its output, so
    the source must re-drive it after a reset (``stm32mp1-sdmmc`` does
    in its reset exit phase).
    """

    id: str | None
    source: IRQRef
    target: IRQRef
    provenance: Provenance | None = None
    invert: bool = field(default=False, kw_only=True)


@dataclass(frozen=True)
class IRQOutput(_Frozen):
    """
    A device's declared IRQ output: local ``name``, numbered or named line.

    Not declared in section 2.3 although ``DeviceNode.irq_out`` uses it
    (section 6.1: ``IRQOutput("irq", 0)``); the line follows `IRQRef`.
    """

    name: str
    line: int | str


@dataclass(frozen=True)
class IRQInput(_Frozen):
    """A device's declared IRQ input; the counterpart of `IRQOutput`."""

    name: str
    line: int | str


@dataclass(frozen=True)
class PortDecl(_Frozen):
    """An opaque D6 typed external endpoint (section 4.6)."""

    name: str
    kind: str
    direction: Literal['in', 'out', 'inout']
    provenance: Provenance | None = None


# 2.2 Memory map, buses and devices

@dataclass(frozen=True)
class ViewNode(_Frozen):
    """
    An address-space view (D65, section 2.2).

    ``base`` is ``"system"`` (show the system memory at priority
    ``base_priority``, -1 by default) or ``None`` (start empty).  A view
    is a container wherever memory nodes and device MMIO mappings take
    one, and a link target.
    """

    id: str
    base: Literal['system'] | None
    base_priority: int = -1
    provenance: Provenance | None = None


@dataclass(frozen=True)
class SharedRAM(_Frozen):
    """
    A shared-memory backing region of ``size`` bytes (D60, D70; section
    2.2).  Each instance maps windows of it with aliases (``alias_of``
    naming this id); the lowering maps the window of the same name that
    the coordinator handed to the instance (``Machine.shared_memory``)
    as an unmapped shared RAM backing (U356).
    """

    id: str
    size: int
    provenance: Provenance | None = None


@dataclass(frozen=True)
class LinkRef(_Frozen):
    """
    A link property target: a view, memory, device or CAN bus id,
    exactly one (D66; ``can_bus`` names a `CanBusNode`, D77 O12, for a
    CAN controller's ``canbus`` link).
    """

    view: str | None = None
    memory: str | None = None
    device: str | None = None
    can_bus: str | None = None


#: the `LinkRef` fields, one of which a link sets
LINK_KINDS = ('view', 'memory', 'device', 'can_bus')

# Linux IFNAMSIZ, with the terminating NUL
_IFNAMSIZ = 16


def valid_can_ifname(ifname: Any) -> bool:
    """
    Whether ``ifname`` is a valid Linux network interface name, as the
    kernel's dev_valid_name(): a str of 1 to 15 bytes, not ``.`` or
    ``..``, without ``/``, ``:``, whitespace or NUL.  Whether a host has
    the interface is not checked.
    """
    if not isinstance(ifname, str):
        return False
    try:
        raw = ifname.encode()
    except UnicodeEncodeError:
        return False
    return (0 < len(raw) < _IFNAMSIZ and ifname not in ('.', '..') and
            not any(c in ifname for c in '/:\0') and
            not any(c.isspace() for c in ifname))


@dataclass(frozen=True)
class CanHostSpec(_Frozen):
    """
    The host bridge of a `CanBusNode` (D77 O2 stage A, O12): ``kind``
    ``socketcan`` (QEMU's ``can-host-socketcan``, Linux only) on the host
    interface ``ifname``; ``ensure_fd`` fails the construction unless the
    interface takes CAN FD; ``error_frames`` passes host error frames to
    the bus (dropped by default).
    """

    ifname: str = 'vcan0'
    kind: Literal['socketcan'] = 'socketcan'
    ensure_fd: bool = False
    error_frames: bool = False


@dataclass(frozen=True)
class CanBusNode(_Frozen):
    """
    A CAN bus of the machine (D77 O12), lowered to a QEMU ``can-bus``
    object (``Machine.add_can_bus(id)``); controllers join it with a
    ``LinkRef(can_bus=id)`` link.  ``host`` bridges it to a host CAN
    interface (``Machine.add_can_host``); None keeps it internal.
    """

    id: str
    host: CanHostSpec | None = None
    provenance: Provenance | None = None


#: the network backend kinds a `NetdevSpec` (and
#: ``pyqemu.board.Machine.add_netdev``) takes (D92 Q7, N3), each with
#: the QAPI ``Netdev`` members of that type (``qapi/net.json``) it may
#: set; a member QAPI requires is in `NETDEV_REQUIRED`.  ``user``
#: (slirp) only with ``slirp=True``, an explicit request (D47, D93);
#: ``x-pyqemu-link`` (E3) only in a ``--enable-pyqemu-link`` build
#: (QEMU refuses it otherwise).  These are the kinds D92 Q7 names; the
#: macOS ``vmnet-*`` host backends are reached through the U328 uplink
#: (``pyqemu.link.uplink.HOST_BACKENDS``, D93), not offered here.
#: The option sets are a hand copy of the QAPI ``Netdev*Options``
#: members of ``qapi/net.json`` (checked against it 2026-12-31, U492);
#: a QAPI change needs the same change here, and ``TestNetdevQapi`` in
#: ``tests/pyqemu/test_ir.py`` (U499) ties them to the in-tree schema.
NETDEV_OPTIONS = FrozenMap({
    'tap': frozenset({
        'ifname', 'fd', 'fds', 'script', 'downscript', 'br', 'helper',
        'sndbuf', 'vnet_hdr', 'vhost', 'vhostfd', 'vhostfds',
        'vhostforce', 'queues', 'poll-us', 'x-permit-local-migration'}),
    'bridge': frozenset({'br', 'helper'}),
    'stream': frozenset({'addr', 'server', 'reconnect-ms'}),
    'dgram': frozenset({'local', 'remote'}),
    'socket': frozenset({'fd', 'listen', 'connect', 'mcast', 'localaddr',
                         'udp'}),
    'hubport': frozenset({'hubid', 'netdev'}),
    'x-pyqemu-link': frozenset({'chardev', 'peer-id', 'port', 'auth',
                                'token-secret', 'heartbeat-ms'}),
    'user': frozenset({
        'hostname', 'restrict', 'ipv4', 'ipv6', 'ip', 'net', 'host',
        'tftp', 'bootfile', 'dhcpstart', 'dns', 'dnssearch', 'domainname',
        'ipv6-prefix', 'ipv6-prefixlen', 'ipv6-host', 'ipv6-dns', 'smb',
        'smbserver', 'hostfwd', 'guestfwd', 'tftp-server-name'}),
})
NETDEV_KINDS = tuple(NETDEV_OPTIONS)
#: kind -> the QAPI members it must set
NETDEV_REQUIRED = FrozenMap({
    'stream': frozenset({'addr'}), 'hubport': frozenset({'hubid'}),
    'x-pyqemu-link': frozenset({'chardev', 'peer-id', 'auth'}),
})
#: the kind only an explicit request (``slirp=True``) may use
NETDEV_SLIRP = 'user'
_NETDEV_ID = re.compile(r'[A-Za-z][A-Za-z0-9_.-]*\Z')


def _netdev_value_problem(value: Any, where: str) -> str | None:
    if isinstance(value, (bool, int)):
        return None
    if isinstance(value, str):
        return None if '\0' not in value else f'{where}: a str with NUL'
    if isinstance(value, Mapping):
        for k, v in value.items():
            if not isinstance(k, str) or not k:
                return f'{where}: keys must be non-empty str'
            problem = _netdev_value_problem(v, f'{where}.{k}')
            if problem:
                return problem
        return None
    if isinstance(value, (list, tuple)):
        for n, v in enumerate(value):
            problem = _netdev_value_problem(v, f'{where}[{n}]')
            if problem:
                return problem
        return None
    return (f'{where}: {type(value).__name__} is not a QAPI value (str, '
            'int, bool, or a mapping or list of them)')


def netdev_problem(name: Any, kind: Any, options: Any,
                   slirp: Any = False) -> str | None:
    """
    What is wrong with the network backend ``name`` of ``kind`` with
    ``options`` (D92 Q7, N3), or None: ``name`` a QEMU id (a letter,
    then letters, digits, ``-``, ``.`` or ``_``); ``kind`` one of
    `NETDEV_KINDS`, `NETDEV_SLIRP` only with ``slirp`` true and
    ``slirp`` only with it; ``options`` a mapping of the kind's QAPI
    members (`NETDEV_OPTIONS`, with every `NETDEV_REQUIRED` one) to
    QAPI values (str without NUL, int, bool, or mappings and lists of
    them, as QMP ``netdev_add`` takes them: ``fd`` is a str).  The
    values' QAPI types are QEMU's to check.  Shared by `NetdevSpec`
    validation and ``Machine.add_netdev``.  Pure Python.
    """
    if not isinstance(name, str) or not _NETDEV_ID.match(name):
        return (f'netdev id {name!r} is not a QEMU id (a letter, then '
                'letters, digits, "-", "." or "_")')
    if not isinstance(slirp, bool):
        return 'slirp must be a bool'
    if not isinstance(kind, str) or kind not in NETDEV_OPTIONS:
        return (f'unknown netdev kind {kind!r} (one of '
                f'{", ".join(NETDEV_KINDS)})')
    if kind == NETDEV_SLIRP and not slirp:
        return (f'netdev {name!r}: the {NETDEV_SLIRP} (slirp) backend '
                'needs an explicit slirp=True')
    if slirp and kind != NETDEV_SLIRP:
        return (f'netdev {name!r}: slirp=True is for the '
                f'{NETDEV_SLIRP} kind only')
    if not isinstance(options, Mapping):
        return f'netdev {name!r}: options must be a mapping'
    allowed = NETDEV_OPTIONS[kind]
    for k, v in options.items():
        if not isinstance(k, str) or k not in allowed:
            return (f'netdev {name!r}: {k!r} is not an option of a '
                    f'{kind} netdev (one of {", ".join(sorted(allowed))})')
        problem = _netdev_value_problem(v, f'netdev {name!r}: {k}')
        if problem:
            return problem
    missing = sorted(NETDEV_REQUIRED.get(kind, frozenset()) - set(options))
    if missing:
        return (f'netdev {name!r}: a {kind} netdev needs '
                f'{", ".join(missing)}')
    return None


def netdev_json(name: str, kind: str, options: Mapping) -> dict:
    """The QMP ``netdev_add`` arguments of a checked netdev (mutable)."""
    def thaw(v):
        if isinstance(v, Mapping):
            return {k: thaw(x) for k, x in v.items()}
        if isinstance(v, (list, tuple)):
            return [thaw(x) for x in v]
        return v
    return {'id': name, 'type': kind,
            **{k: thaw(v) for k, v in options.items()}}


@dataclass(frozen=True)
class NetdevSpec(_Frozen):
    """
    A network backend of the machine (D92 Q7, N3), lowered to a QEMU
    netdev (``Machine.add_netdev(id, kind, slirp=slirp, **options)``,
    QMP ``netdev_add``'s path) before the devices; a NIC joins it with
    its ``netdev`` string property set to ``id`` (a NIC's ``netdev``
    is a qdev ``str``, not a QOM link).  ``kind`` and ``options`` as
    `netdev_problem` checks them; ``slirp`` is the explicit request the
    ``user`` kind needs.
    """

    id: str
    kind: str
    options: Mapping[str, Any] = _map()
    slirp: bool = False
    provenance: Provenance | None = None


def _link_ref(value: Any) -> Any:
    """Normalize a `LinkRef` or the ``"view:<id>"`` sugar; else unchanged."""
    if isinstance(value, str) and value.startswith('view:'):
        return LinkRef(view=value[len('view:'):])
    return value


@dataclass(frozen=True)
class MemoryNode(_Frozen):
    """
    A RAM, ROM, alias or container memory region, mapped at base in the
    system memory or, when container names another (container) node or
    a view, at offset base in it.  owner is None in v0 (machine-owned).
    """

    id: str
    kind: Literal['ram', 'rom', 'alias', 'container']
    base: int
    size: int
    priority: int = 0
    container: str | None = None
    owner: str | None = None
    alias_of: str | None = None
    alias_offset: int = 0
    read_only: bool = False
    provenance: Provenance | None = None


@dataclass(frozen=True)
class BusNode(_Frozen):
    """The system bus or a QOM bus provided by a device."""

    id: str
    kind: str
    provider: str | None = None
    local_name: str | None = None
    provenance: Provenance | None = None


@dataclass(frozen=True)
class MMIOMapping(_Frozen):
    """The mapping of a device's sysbus MMIO region ``region``."""

    region: int
    base: int
    size: int | None = None
    priority: int = 0
    container: str | None = None
    provenance: Provenance | None = None


@dataclass(frozen=True)
class DeviceNode(_Frozen):
    """A device, CPU or SoC of the machine."""

    id: str
    role: Literal['device', 'cpu', 'soc'] = 'device'
    compatible: tuple[str, ...] = ()
    impl: Impl | None = None
    qom_type: str | None = None
    props: Mapping[str, Scalar] = _map()
    bus: str | None = None
    bus_address: int | None = None
    mmio: tuple[MMIOMapping, ...] = ()
    registers: RegisterBlock | None = None
    python: PythonImpl | None = None
    clock_in: Mapping[str, ClockRef] = _map()
    clock_out: Mapping[str, str] = _map()
    links: Mapping[str, LinkRef] = _map()
    irq_out: tuple[IRQOutput, ...] = ()
    irq_in: tuple[IRQInput, ...] = ()
    hooks: tuple[Hook, ...] = ()
    enabled: bool = True
    provenance: Provenance | None = None


@dataclass(frozen=True)
class MachineIR(_Frozen):
    """The normalized machine definition (section 2.1)."""

    name: str
    target: str
    compatible: tuple[str, ...] = ()
    description: str | None = None
    props: Mapping[str, Scalar] = _map()
    sources: tuple[SourceRef, ...] = ()
    memory: tuple[MemoryNode, ...] = ()
    views: tuple[ViewNode, ...] = ()
    shared_memory: tuple[SharedRAM, ...] = ()
    buses: tuple[BusNode, ...] = ()
    clocks: tuple[ClockNode, ...] = ()
    controllers: tuple[InterruptController, ...] = ()
    devices: tuple[DeviceNode, ...] = ()
    irq_links: tuple[IRQLink, ...] = ()
    firmware: tuple[FirmwareImage, ...] = ()
    boot: BootSpec | None = None
    overrides: tuple[Override, ...] = ()
    hooks: tuple[Hook, ...] = ()
    ports: tuple[PortDecl, ...] = ()
    can_buses: tuple[CanBusNode, ...] = ()
    netdevs: tuple[NetdevSpec, ...] = ()


# 2.6 Alias table

@dataclass(frozen=True)
class PropExpr(_Frozen):
    """A literal property value or a ``dts:``/``svd:`` source expression."""

    value: Scalar | None = None
    source: str | None = None


@dataclass(frozen=True)
class MMIOMapper(_Frozen):
    """Binds a DTS/SVD base and size to a sysbus MMIO region index."""

    region: int
    base_from: str = 'dts:reg'
    size_from: str | None = 'dts:reg'
    priority: int = 0
    container: str | None = None


@dataclass(frozen=True)
class IRQMapper(_Frozen):
    """Binds a device output line to a controller input from DTS."""

    output: int | str
    controller: str | None = None
    target_line_from: str | None = 'dts:interrupts'
    cells: str | None = None


@dataclass(frozen=True)
class ClockMapper(_Frozen):
    """Binds a device input clock to a DTS clock reference."""

    input: str
    source_from: str = 'dts:clocks'
    name_from: str | None = 'dts:clock-names'
    period_mul: int = 1
    period_div: int = 1


@dataclass(frozen=True)
class AliasEntry(_Frozen):
    """An alias table row: a DTS ``compatible`` to an implementation."""

    compatible: str
    impl: Impl
    qom_type: str | None = None
    python: PythonImpl | None = None
    props: Mapping[str, PropExpr] = _map()
    mmio: tuple[MMIOMapper, ...] = ()
    irq: tuple[IRQMapper, ...] = ()
    clocks: tuple[ClockMapper, ...] = ()
    hooks: tuple[Hook, ...] = ()


def _alias_table(aliases: Any) -> dict[str, AliasEntry]:
    """
    ``aliases`` (None, a mapping or an iterable of entries) by key.

    Shared by the DTS importer and alias resolution so the importer
    keeps no duplicate copy and stays independent of the construct
    layer.
    """
    if aliases is None:
        return {}
    items = (list(aliases.items()) if isinstance(aliases, Mapping)
             else [(getattr(e, 'compatible', None), e) for e in aliases])
    table: dict[str, AliasEntry] = {}
    for key, e in items:
        if not isinstance(e, AliasEntry):
            raise AliasLookupError(
                f'alias table: not an AliasEntry: {type(e).__name__}',
                at=str(key))
        if key != e.compatible:
            raise AliasLookupError(
                f'alias table key {key!r} is not the entry\'s compatible '
                f'{e.compatible!r}', at=str(key))
        if key in table:
            raise AliasLookupError(f'duplicate alias {key!r}', at=key)
        table[key] = e
    return table
