# SPDX-License-Identifier: GPL-2.0-or-later
"""
pyqemu.svd: the CMSIS-SVD importer into the machine IR (U22; D3, D18, D22).

Parses a pinned CMSIS-SVD file into normalized `pyqemu.ir.RegisterBlock`
values plus peripheral, address-block and interrupt metadata, and joins
that metadata against caller-supplied expectations (`cross_check`).
This is the L2 importer of
.agents/knowledge/patterns/machine-definition-schema.md (sections 2.4,
3.1, 3.2; OC5, OC9, OC10, OC11).  Pure Python, standard library only
(``xml.parsers.expat``); importing it imports no extension and no QEMU
code, and nothing here runs at guest runtime (D18).

Public API
==========

``load_svd(path, *, source_id, catalog_sha256) -> SvdImport``
    Read a local file, verify it, parse it.  A ``.gz`` suffix is
    rejected (`UnsupportedSvdFeature`) after the hash check.

``parse_svd(data, *, source_id, catalog_sha256, origin='<memory>')``
    Parse bytes.  The SHA-256 of ``data`` must equal the catalogue pin
    ``catalog_sha256`` (64 hex digits) or `ProvenanceError` is raised
    before any XML is read: an unverified input is refused (D22, OC10).
    Gzip data (magic ``1f 8b``) is `UnsupportedSvdFeature` in v0 (OC5).
    Resolving, fetching and caching inputs is the OC4 stage (U260), not
    this module: callers hand it bytes and the pin from the catalogue.

``expectations_from_dts(imported) -> tuple[PeripheralExpectation, ...]``
    Build the section 3.2 expectations from a `pyqemu.dts.DtsImport`
    (`PeripheralExpectation` base/size from the alias-applied
    `MMIOMapping` or the first decoded DTS ``reg``; `IRQExpectation`
    number/controller from the decoded interrupts).  A container-relative
    `MMIOMapping` raises `ValueError` (no absolute base before W4).

``cross_check(imported, expectations, *, svd_only=False, controller=None)``
    The section 3.2 cross-check of an `SvdImport` against
    `PeripheralExpectation`s; returns a `CrossCheckReport` or raises
    `ImportMismatchError`.

Result types (frozen, recursively immutable like `pyqemu.ir`):
`SvdImport` (device, peripherals, diagnostics, provenance), `SvdDevice`,
`SvdPeripheral` (name, base, normalized `RegisterBlock`, interrupts,
alternate registers, provenance), `SvdInterrupt`,
`PeripheralExpectation`, `IRQExpectation`, `CrossCheckMatch` and
`CrossCheckReport`.

Accepted dialect (OC5: the common CMSIS-SVD 1.3 subset)
========================================================

- ``<device>``: ``name`` (required), ``version``, ``description``,
  ``vendor`` (metadata); ``width`` (required; 8/16/32/64, else
  `UnsupportedSvdFeature`) becomes ``RegisterBlock.width``;
  ``addressUnitBits`` (required; only 8 is supported, else
  `UnsupportedSvdFeature`); ``size``/``access``/``resetValue``/
  ``resetMask`` start the register-property cascade.
- ``<cpu>``: its text children are recorded in ``SvdDevice.cpu`` and are
  not used to build anything.  Endianness is guest-visible and is never
  guessed: ``cpu/endian`` (or a device-level ``<endianness>``; both
  present and different is `SvdSchemaError`) gives
  ``RegisterBlock.endian`` (``little``/``big``; ``selectable``/``other``
  are `UnsupportedSvdFeature`).  A ``<cpu>`` without ``<endian>`` is
  `SvdSchemaError`.  A file stating no endianness at all is
  `SvdSchemaError` unless the caller passes ``default_endian`` explicitly
  (then warning ``SVD-ENDIAN-CALLER`` records the caller's choice).
- ``<peripheral>``: ``name`` and ``baseAddress`` are required (absent or
  malformed is `SvdSchemaError`); ``addressBlock`` (``offset``, ``size``,
  ``usage`` required; usage registers/buffer/reserved) is recorded as an
  absolute `AddressBlock`; ``interrupt`` (``name``, ``value`` required,
  ``description``; an exact repeat of name and value is dropped with
  warning ``SVD-DUPLICATE-INTERRUPT``, as STM32F405 lists EXTI9_5 twice;
  one name with two values is `DuplicateNameError`); ``registers``.
  Peripheral arrays (``dim`` on a peripheral) are
  `UnsupportedSvdFeature`.  ``alternatePeripheral`` is recorded
  (``SvdPeripheral.alternate_of``, warning ``SVD-ALTERNATE-PERIPHERAL``)
  and exempts that pair from the overlap check.  Two peripherals with
  the same base or overlapping blocks are `SvdSchemaError`; a duplicate
  peripheral name is `DuplicateNameError`.
- ``derivedFrom``: the attribute (CMSIS form, used by STM32F405) or an
  equivalent ``<derivedFrom>`` child (both present and different is
  `SvdSchemaError`) on a peripheral, cluster, register, field or
  enumeratedValues.  The base element is resolved (recursively) and
  copied, then every child *tag* present locally replaces all base
  children of that tag (so a local ``<fields>`` replaces the base
  fields).  This is the CMSIS-SVD rule "the derived element copies all
  elements of the base and overrides those it states": a ``dim``,
  ``dimIncrement``, ``dimIndex``, ``alternateRegister`` or
  ``alternateGroup`` of the base is inherited unless the derived element
  restates it, so a register derived from an array ``R%s`` is an array
  too (its own name without ``%s`` then expands as ``name[index]`` with
  the usual warning).  Interrupts are never inherited by a derived
  peripheral: an interrupt line belongs to one peripheral instance; when
  the base has interrupts and the derived peripheral declares none,
  warning ``SVD-INTERRUPTS-NOT-INHERITED`` is recorded.  References: a
  peripheral name; a sibling name in the same container (cluster,
  register, field); for an enumeratedValues name, the same field, the
  same register, then a unique match in the peripheral; or a dotted
  path ``PERIPH.[CLUSTER.]REG[.FIELD[.ENUM]]`` (or the same path
  relative to the current peripheral).  A missing target, a cycle or a
  chain deeper than `MAX_DERIVE_DEPTH` is `NormalizeError`.  The
  normalized ``Register.derived_from`` is always None;
  ``SvdPeripheral.derived_from`` records the peripheral's base name as
  metadata.
- Register properties cascade device -> peripheral -> cluster ->
  register (``size``, ``access``, ``resetValue``, ``resetMask``).
  Inherited reset values and masks are masked to the register width; a
  value given on the register itself that does not fit is
  `RegisterSchemaError`.  A register whose resolved ``resetValue`` or
  ``resetMask`` is missing is `RegisterSchemaError`: never a silent zero
  (OC5); an L3 override supplies it.  Register ``size`` must resolve to
  8/16/32/64 (wider than 64 or another width is
  `UnsupportedSvdFeature`, 0 or unresolved `SvdSchemaError`).
- Access: ``read-only``->RO, ``write-only``->WO, ``read-write``->RW,
  ``writeOnce``->WRITE_ONCE, ``read-writeOnce``->RW_ONCE; anything else
  is `SvdSchemaError`.  A field without access inherits the register's.
  A register whose access does not resolve through the cascade takes it
  from its fields only when every field states one explicitly (all
  equal: that access; a mix of RO/WO/RW: RW; a mix involving a
  write-once access: `RegisterSchemaError`) and records warning
  ``SVD-ACCESS-FROM-FIELDS``; otherwise `RegisterSchemaError`.  This
  inference departs from "absent inherits the cascade" and awaits user
  sign-off; the pinned STM32F405 SVD needs it for 90 register
  definitions (118 warnings counting derived-peripheral copies), every
  one of them with mixed field accesses, so inferred RW.
- ``<field>``: ``bitOffset`` [+ ``bitWidth``, 1 when absent with warning
  ``SVD-FIELD-WIDTH-DEFAULT``], ``lsb`` + ``msb`` or ``bitRange``
  ``[msb:lsb]``, exactly one style (else `SvdSchemaError`), normalized
  to ``lsb``/``width``.  A field outside the register width is
  `RegisterSchemaError`, overlapping fields `RegisterConflictError`,
  duplicate field names `DuplicateNameError`.
- ``<modifiedWriteValues>``: oneToClear->W1C, oneToSet->W1S,
  oneToToggle->W1T, zeroToClear->Z0C, zeroToSet->Z0S, zeroToToggle->Z0T,
  clear->CLEAR, set->SET, modify->MODIFY.  ``<readAction>``:
  clear->CLEAR, set->SET, modify->MODIFY, modifyExternal->
  MODIFY_EXTERNAL.  An unknown value is `SvdSchemaError` (the value is
  outside the SVD schema's enumeration).  Actions QEMU's Register API
  has no mask for (every write action but MODIFY/W1C, every read action
  but READ/CLEAR) and the write-once accesses are recorded in the IR
  with warning ``SVD-ACTION-NEEDS-HOOK``/``SVD-ACCESS-NEEDS-HOOK``: the
  consumer (U257/U23) must attach a hook or override or refuse.  A
  field without an action inherits the register's when the field
  access permits it.  An explicit write action on a read-only element,
  an explicit read action on a write-only element or a write constraint
  on a read-only register or field is `RegisterSchemaError`.
- ``<enumeratedValues>`` -> ``Field.enum``: ``name`` (the field name
  when absent), ``usage`` (read/write/read-write, default read-write),
  ``enumeratedValue`` (``name``; ``value`` or ``isDefault``; a value
  None only for the default).  More than one set on a field, and
  don't-care ``x`` digits in a value, are `UnsupportedSvdFeature`.
- ``<writeConstraint>``: ``writeAsRead``, ``useEnumeratedValues`` or
  ``range`` (``minimum``/``maximum``) -> `WriteConstraint` metadata,
  always with warning ``SVD-WRITE-CONSTRAINT``: QEMU does not enforce
  it.  On a register (the IR has no slot) it is validated and dropped
  with warning ``SVD-WRITE-CONSTRAINT-DROPPED``.
- ``<dim>``/``<dimIncrement>``/``<dimIndex>`` on clusters, registers and
  fields are expanded: ``dim > 1`` without ``dimIncrement`` is
  `NormalizeError`; ``dimIndex`` is a comma list, a numeric range
  ``3-6`` or a letter range ``A-D`` (default ``0..dim-1``) and must have
  ``dim`` entries; ``%s`` (or ``[%s]``) in the name is replaced by the
  index; a name without a placeholder becomes ``name[index]`` with
  warning ``SVD-DIM-NO-PLACEHOLDER``.  ``%s`` in an enumeratedValues
  name of an expanded field takes the field's index.  Expanded elements
  carry ``array_index`` (positions, outer first) and ``cluster_path``
  (expanded cluster names); no ``dim`` survives in the output.  Register
  increments are bytes, field increments bits.
- Registers carrying ``alternateRegister``/``alternateGroup`` are
  alternate views of an address: they are kept out of the normal-form
  ``RegisterBlock.registers`` (which must not overlap) and listed in
  ``SvdPeripheral.alternates`` with warning ``SVD-ALTERNATE-REGISTER``;
  an L3 override selects one explicitly.  An ``alternateRegister``
  naming no normal-form register of the same cluster is unresolved (the
  pinned ST STM32MP157x.svd v1.7 has one, in ``ETH_DMA``): the register
  is no alternate view of anything, so it stays in the normal form, at
  its document position, with warning ``SVD-ALTERNATE-UNRESOLVED``, and
  the normal-form checks (overlap, address blocks) apply to it
  (U368, user decision 2026-12-25, amending the U264 rule).  An
  ``alternateRegister`` that does not overlap the register it names is
  `SvdSchemaError`; an ``alternateGroup``-only register that overlaps
  no normal-form register is `SvdSchemaError` too (it would describe a
  hole, which the importer does not fill silently).
- Addresses are unsigned 64-bit: a ``baseAddress`` above 2**64-1, an
  address block, cluster offset (concatenated, with dim strides) or
  register byte range that wraps past 2**64-1 is `SchemaError`
  (section 2.7 arithmetic wrap).  Field ``lsb + width`` is bounded by
  the register width.
- Overlapping registers of the normal form (including dim strides) are
  `RegisterConflictError`; duplicate expanded names (per cluster path)
  `DuplicateNameError`; when a peripheral has address blocks, a register
  not fully inside one of them is `SvdSchemaError`.
- Numbers: decimal, ``0x`` hex, ``#`` binary, case-insensitive, an
  optional ``+``.  Scale suffixes (``k``/``M``/``G``/``T``) are
  `UnsupportedSvdFeature`; anything else malformed is `SvdSchemaError`.
- Malformed XML, a DOCTYPE/entity declaration, a root other than
  ``<device>`` or a missing required element is `SvdSchemaError` with a
  ``origin:line:xml-path`` locator in the message and in ``err.at``.
- Ignored with a warning (never guessed): ``protection``,
  ``vendorExtensions``, ``disableCondition``, ``alternateCluster``
  (``SVD-IGNORED-ELEMENT``), unknown elements (``SVD-UNKNOWN-ELEMENT``)
  and unknown attributes (``SVD-UNKNOWN-ATTRIBUTE``).  Documentation and
  C-header elements (``displayName``, ``groupName``, ``headerStructName``,
  ``dimName``, ``dataType`` ...) are ignored silently.

Diagnostic codes (stable; all severity ``warning`` - errors raise)
==================================================================

Import: SVD-ENDIAN-CALLER, SVD-FIELD-WIDTH-DEFAULT,
SVD-ACCESS-FROM-FIELDS, SVD-ACCESS-NEEDS-HOOK, SVD-ACTION-NEEDS-HOOK,
SVD-WRITE-CONSTRAINT, SVD-WRITE-CONSTRAINT-DROPPED,
SVD-DIM-NO-PLACEHOLDER, SVD-ALTERNATE-REGISTER, SVD-ALTERNATE-UNRESOLVED,
SVD-ALTERNATE-PERIPHERAL,
SVD-DUPLICATE-INTERRUPT, SVD-INTERRUPTS-NOT-INHERITED,
SVD-IGNORED-ELEMENT, SVD-UNKNOWN-ELEMENT, SVD-UNKNOWN-ATTRIBUTE.
Cross-check: XCHK-SIZE-SMALLER, XCHK-SIZE-LARGER, XCHK-NAME-DRIFT,
XCHK-IRQ-NAME-DRIFT, XCHK-IRQ-NOT-IN-SVD, XCHK-IRQ-UNEXPECTED,
XCHK-SVD-UNMATCHED, XCHK-SVD-ONLY.

A diagnostic's ``at`` (and an error's) is ``origin:line:xml-path``, the
xml path naming elements by ``name``, e.g.
``STM32F405.svd:1234:/device/peripherals/peripheral[USART2]/registers/
register[CR1]``.  For an element produced by ``derivedFrom`` both the
path and the line are the derived (local) element's.

Provenance: `SvdImport.provenance`, each peripheral's and each
register's `Provenance` carry ``source='svd'``, the catalogue
``source_id``, the locator and the verified ``catalog_sha256``.  Field
provenance is None (the register's covers it).

State: every result is frozen; all working state lives in one
`_Importer` per call.  Module tables are immutable.  No mutable module
or class state exists (D1, OC11).
"""

import hashlib
import os
import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal
from xml.parsers import expat

if TYPE_CHECKING:
    from .dts import DtsImport

from .ir import (
    Access,
    AddressBlock,
    Diagnostic,
    DuplicateNameError,
    EnumSet,
    EnumValue,
    Field,
    FrozenMap,
    FrozenValue,
    ImportMismatchError,
    NormalizeError,
    Provenance,
    ProvenanceError,
    ReadAction,
    Register,
    RegisterBlock,
    RegisterConflictError,
    RegisterSchemaError,
    SchemaError,
    SvdSchemaError,
    UnknownReferenceError,
    UnsupportedSvdFeature,
    WriteAction,
    WriteConstraint,
)

__all__ = (
    'load_svd', 'parse_svd', 'expectations_from_dts', 'cross_check',
    'SvdImport', 'SvdDevice', 'SvdPeripheral', 'SvdInterrupt',
    'PeripheralExpectation', 'IRQExpectation', 'CrossCheckMatch',
    'CrossCheckReport', 'MAX_DERIVE_DEPTH',
)

#: The longest ``derivedFrom`` chain followed before `NormalizeError`.
MAX_DERIVE_DEPTH = 16

_ACCESS = FrozenMap({
    'read-only': Access.RO,
    'write-only': Access.WO,
    'read-write': Access.RW,
    'writeOnce': Access.WRITE_ONCE,
    'read-writeOnce': Access.RW_ONCE,
})
_WRITE_ACTION = FrozenMap({
    'oneToClear': WriteAction.W1C,
    'oneToSet': WriteAction.W1S,
    'oneToToggle': WriteAction.W1T,
    'zeroToClear': WriteAction.Z0C,
    'zeroToSet': WriteAction.Z0S,
    'zeroToToggle': WriteAction.Z0T,
    'clear': WriteAction.CLEAR,
    'set': WriteAction.SET,
    'modify': WriteAction.MODIFY,
})
_READ_ACTION = FrozenMap({
    'clear': ReadAction.CLEAR,
    'set': ReadAction.SET,
    'modify': ReadAction.MODIFY,
    'modifyExternal': ReadAction.MODIFY_EXTERNAL,
})
# What QEMU's RegisterAccessInfo expresses natively (ro/w1c/cor masks).
_NATIVE_WRITE = frozenset({WriteAction.MODIFY, WriteAction.W1C})
_NATIVE_READ = frozenset({ReadAction.READ, ReadAction.CLEAR})
_ONCE = frozenset({Access.WRITE_ONCE, Access.RW_ONCE})
_WIDTHS = frozenset({8, 16, 32, 64})
_USAGES = frozenset({'registers', 'buffer', 'reserved'})
_ENUM_USAGES = frozenset({'read', 'write', 'read-write'})
_PROPS = ('size', 'access', 'resetValue', 'resetMask')
_DIM = frozenset({'dim', 'dimIncrement', 'dimIndex'})
_WARN_IGNORED = frozenset({'protection', 'vendorExtensions',
                           'disableCondition', 'alternateCluster'})

# Per element: the children this importer interprets, and the
# documentation/header-only children it ignores silently.  Anything
# else is a warning (_WARN_IGNORED or unknown).
_KNOWN = FrozenMap({
    'device': frozenset({'name', 'version', 'description', 'vendor', 'cpu',
                         'addressUnitBits', 'width', 'peripherals',
                         'endianness',
                         *_PROPS}),
    'peripheral': frozenset({'name', 'baseAddress', 'addressBlock',
                             'interrupt', 'registers', 'description',
                             'groupName', 'derivedFrom',
                             'alternatePeripheral', *_PROPS, *_DIM}),
    'cluster': frozenset({'name', 'addressOffset', 'register', 'cluster',
                          'description', 'derivedFrom', *_PROPS, *_DIM}),
    'register': frozenset({'name', 'addressOffset', 'fields', 'description',
                           'derivedFrom', 'modifiedWriteValues',
                           'readAction', 'writeConstraint',
                           'alternateRegister', 'alternateGroup',
                           *_PROPS, *_DIM}),
    'field': frozenset({'name', 'description', 'bitOffset', 'bitWidth',
                        'lsb', 'msb', 'bitRange', 'access',
                        'modifiedWriteValues', 'readAction',
                        'writeConstraint', 'enumeratedValues', 'derivedFrom',
                        *_DIM}),
    'enumeratedValues': frozenset({'name', 'usage', 'enumeratedValue',
                                   'derivedFrom'}),
    'enumeratedValue': frozenset({'name', 'description', 'value',
                                  'isDefault'}),
    'addressBlock': frozenset({'offset', 'size', 'usage'}),
    'interrupt': frozenset({'name', 'description', 'value'}),
    'writeConstraint': frozenset({'writeAsRead', 'useEnumeratedValues',
                                  'range'}),
    'range': frozenset({'minimum', 'maximum'}),
    'peripherals': frozenset({'peripheral'}),
    'registers': frozenset({'register', 'cluster'}),
    'fields': frozenset({'field'}),
})
_SILENT = FrozenMap({
    'device': frozenset({'vendorID', 'series', 'licenseText',
                         'headerSystemFilename', 'headerDefinitionsPrefix'}),
    'peripheral': frozenset({'version', 'prependToName', 'appendToName',
                             'headerStructName', 'dimName',
                             'dimArrayIndex'}),
    'cluster': frozenset({'headerStructName', 'dimName', 'dimArrayIndex'}),
    'register': frozenset({'displayName', 'dataType', 'dimName',
                           'dimArrayIndex'}),
    'field': frozenset({'dimName', 'dimArrayIndex'}),
    'enumeratedValues': frozenset({'headerEnumName'}),
})
_DERIVABLE = frozenset({'peripheral', 'cluster', 'register', 'field',
                        'enumeratedValues'})
_NUMBER = re.compile(r'\+?(?:0x(?P<hex>[0-9a-f]+)|#(?P<bin>[01x]+)'
                     r'|(?P<dec>[0-9]+))', re.I)
_SCALED = re.compile(r'\+?(?:0x[0-9a-f]+|[0-9]+)[kmgt]', re.I)
_LABEL = re.compile(r'[_0-9a-zA-Z]+')
_BIT_RANGE = re.compile(r'\[\s*(\S+?)\s*:\s*(\S+?)\s*\]')
_SHA256 = re.compile(r'[0-9a-f]{64}')
_U64_MAX = (1 << 64) - 1
_ENDIANS = frozenset({'little', 'big'})


# Result types

@dataclass(frozen=True)
class SvdDevice(FrozenValue):
    """
    The ``<device>`` metadata.

    ``width`` and ``endian`` are copied to every `RegisterBlock`;
    ``cpu`` holds the ``<cpu>`` text children, metadata only (the CPU
    comes from DTS/alias properties).
    """

    name: str
    width: int
    endian: Literal['little', 'big']
    address_unit_bits: int
    version: str | None = None
    description: str | None = None
    vendor: str | None = None
    schema_version: str | None = None
    cpu: Mapping[str, str] = field(default_factory=FrozenMap)


@dataclass(frozen=True)
class SvdInterrupt(FrozenValue):
    """One ``<interrupt>`` of a peripheral: CPU interrupt number ``value``."""

    name: str
    value: int
    description: str | None = None


@dataclass(frozen=True)
class SvdPeripheral(FrozenValue):
    """
    One ``<peripheral>`` after ``derivedFrom`` resolution and expansion.

    ``registers.address_blocks`` are absolute; register offsets are
    relative to ``base``.  ``registers.peripheral`` is the SVD name
    until U24 joins the block to a `DeviceNode` id
    (``dataclasses.replace``).  ``alternates`` are the
    ``alternateRegister``/``alternateGroup`` views kept out of the normal
    form.  ``derived_from`` names the base peripheral (metadata).
    """

    name: str
    base: int
    registers: RegisterBlock
    interrupts: tuple[SvdInterrupt, ...] = ()
    alternates: tuple[Register, ...] = ()
    description: str | None = None
    group_name: str | None = None
    derived_from: str | None = None
    alternate_of: str | None = None
    provenance: Provenance | None = None

    @property
    def address_blocks(self) -> tuple[AddressBlock, ...]:
        """The peripheral's absolute address blocks."""
        return self.registers.address_blocks

    @property
    def extent(self) -> int:
        """
        Bytes from ``base`` to the end of the last block or register.
        """
        ends = [b.base + b.size - self.base for b in self.address_blocks]
        ends += [r.offset + r.width // 8 for r in self.registers.registers]
        return max(ends, default=0)


@dataclass(frozen=True)
class SvdImport(FrozenValue):
    """A parsed and normalized SVD file."""

    device: SvdDevice
    peripherals: tuple[SvdPeripheral, ...]
    diagnostics: tuple[Diagnostic, ...]
    provenance: Provenance

    def peripheral(self, name: str) -> SvdPeripheral:
        """The peripheral ``name``, else `UnknownReferenceError`."""
        for p in self.peripherals:
            if p.name == name:
                return p
        raise UnknownReferenceError(f'no SVD peripheral {name!r}',
                                    at=self.provenance.location)

    def at_base(self, base: int) -> SvdPeripheral | None:
        """The peripheral whose ``baseAddress`` is ``base``, or None."""
        for p in self.peripherals:
            if p.base == base:
                return p
        return None


@dataclass(frozen=True)
class IRQExpectation(FrozenValue):
    """
    An interrupt the caller expects for a peripheral.

    ``number`` is the interrupt-controller input (the SVD
    ``<interrupt><value>`` space, e.g. an NVIC line); ``name`` a hint;
    ``controller`` the controller id the number belongs to.
    """

    number: int
    name: str | None = None
    controller: str | None = None


@dataclass(frozen=True)
class PeripheralExpectation(FrozenValue):
    """
    What the topology (DTS ``reg``/``interrupts`` through the alias
    table, or a hand-written IR) expects at ``base``.

    ``id`` is the device id; ``size`` the expected window; ``name`` an
    optional SVD peripheral name hint.
    """

    id: str
    base: int
    size: int | None = None
    name: str | None = None
    irqs: tuple[IRQExpectation, ...] = ()


@dataclass(frozen=True)
class CrossCheckMatch(FrozenValue):
    """An expectation joined to an SVD peripheral by base address."""

    expectation: str
    peripheral: str
    base: int


@dataclass(frozen=True)
class CrossCheckReport(FrozenValue):
    """
    The section 3.2 report.

    ``dts_only``: expectation ids with no SVD peripheral (normal: the
    model or ``unimp`` covers them).  ``svd_unmatched``: SVD peripherals
    with no expectation, not created (OC9).  ``svd_only``: SVD
    peripherals explicitly selected for ``svd_stub`` creation.
    """

    matches: tuple[CrossCheckMatch, ...]
    dts_only: tuple[str, ...]
    svd_unmatched: tuple[str, ...]
    svd_only: tuple[str, ...]
    diagnostics: tuple[Diagnostic, ...]


# Entry points

def load_svd(path: str | os.PathLike, *, source_id: str,
             catalog_sha256: str,
             default_endian: Literal['little', 'big'] | None = None
             ) -> SvdImport:
    """
    Read, verify and parse the SVD file ``path``.

    The hash is checked first (`ProvenanceError`); a ``.gz`` file is then
    `UnsupportedSvdFeature` (v0, OC5).  ``origin`` in locators is the
    file's base name.
    """
    with open(path, 'rb') as f:
        data = f.read()
    origin = os.path.basename(os.fspath(path))
    sha = _verify(data, source_id, catalog_sha256, origin)
    if origin.lower().endswith('.gz'):
        raise UnsupportedSvdFeature(
            f'{origin}: gzip-compressed SVD is not supported in v0',
            at=origin)
    return _parse_verified(data, source_id, sha, origin, default_endian)


def parse_svd(data: bytes, *, source_id: str, catalog_sha256: str,
              origin: str = '<memory>',
              default_endian: Literal['little', 'big'] | None = None
              ) -> SvdImport:
    """
    Verify ``data`` against the catalogue pin and parse it.

    ``source_id`` is the catalogue id recorded in every provenance;
    ``origin`` names the input in locators.  ``default_endian`` is the
    caller's explicit endianness for a file that states none (see the
    module docstring); without it such a file is `SvdSchemaError`.
    """
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError(f'SVD data must be bytes, not {type(data).__name__}')
    data = bytes(data)
    sha = _verify(data, source_id, catalog_sha256, origin)
    return _parse_verified(data, source_id, sha, origin, default_endian)


def _verify(data: bytes, source_id: str, pin: str, origin: str) -> str:
    if not isinstance(source_id, str) or not source_id:
        raise ProvenanceError(f'{origin}: missing catalogue source id',
                              at=origin)
    if not isinstance(pin, str) or not _SHA256.fullmatch(pin.lower()):
        raise ProvenanceError(f'{origin}: catalogue sha256 for {source_id!r} '
                              'is not 64 hex digits', at=origin)
    pin = pin.lower()
    got = hashlib.sha256(data).hexdigest()
    if got != pin:
        raise ProvenanceError(f'{origin}: sha256 {got} does not match the '
                              f'pin {pin} of {source_id!r}', at=origin)
    return pin


def _parse_verified(data: bytes, source_id: str, sha: str, origin: str,
                    default_endian: str | None) -> SvdImport:
    if default_endian is not None and default_endian not in _ENDIANS:
        raise SchemaError(f'default_endian {default_endian!r} is not '
                          "'little' or 'big'")
    if data[:2] == b'\x1f\x8b':
        raise UnsupportedSvdFeature(
            f'{origin}: gzip-compressed SVD is not supported in v0',
            at=origin)
    root = _read_xml(data, origin)
    return _Importer(origin, source_id, sha).run(root, default_endian)


# XML reading

class _Node:
    """A parsed element (working state of one call; never returned)."""

    __slots__ = ('tag', 'attrib', 'children', 'text', 'line', 'derived',
                 'depth', 'dropped')

    def __init__(self, tag: str, attrib: dict, line: int):
        self.tag = tag
        self.attrib = attrib
        self.children: list = []
        self.text: list | str = []
        self.line = line
        self.derived: str | None = None
        self.depth = 0     # derivedFrom links merged into this node
        self.dropped = 0   # base interrupts not inherited (peripheral)

    def child(self, tag: str) -> '_Node | None':
        for c in self.children:
            if c.tag == tag:
                return c
        return None

    def all(self, tag: str) -> list:
        return [c for c in self.children if c.tag == tag]

    def text_of(self, tag: str) -> str | None:
        c = self.child(tag)
        return None if c is None else c.text


def _read_xml(data: bytes, origin: str) -> _Node:
    parser = expat.ParserCreate()
    parser.buffer_text = True
    stack: list = []
    top: list = []

    def start(tag: str, attrib: dict) -> None:
        node = _Node(tag, attrib, parser.CurrentLineNumber)
        if stack:
            stack[-1].children.append(node)
        else:
            top.append(node)
        stack.append(node)

    def end(_tag: str) -> None:
        node = stack.pop()
        node.text = ''.join(node.text).strip()

    def chars(text: str) -> None:
        if stack:
            stack[-1].text.append(text)

    def refuse(*_args) -> None:
        line = parser.CurrentLineNumber
        raise SvdSchemaError(f'{origin}:{line}: DOCTYPE and entity '
                             'declarations are not accepted',
                             at=f'{origin}:{line}')

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = chars
    parser.StartDoctypeDeclHandler = refuse
    parser.EntityDeclHandler = refuse
    try:
        parser.Parse(data, True)
    except expat.ExpatError as e:
        raise SvdSchemaError(f'{origin}:{e.lineno}: malformed XML: '
                             f'{expat.ErrorString(e.code)}',
                             at=f'{origin}:{e.lineno}') from None
    root = top[0]
    if root.tag != 'device':
        raise SvdSchemaError(f'{origin}:{root.line}: root element is '
                             f'<{root.tag}>, not <device>',
                             at=f'{origin}:{root.line}')
    return root


# Scalar parsing

def _err(cls: type, at: str, msg: str) -> Exception:
    return cls(f'{at}: {msg}', at=at)


def _int(text: str | None, at: str, what: str) -> int:
    t = (text or '').strip()
    m = _NUMBER.fullmatch(t)
    if m is None:
        if _SCALED.fullmatch(t):
            raise _err(UnsupportedSvdFeature, at,
                       f'{what} {t!r}: scaled numbers are not supported')
        raise _err(SvdSchemaError, at, f'malformed number {t!r} in {what}')
    if m['hex'] is not None:
        return int(m['hex'], 16)
    if m['bin'] is not None:
        if 'x' in m['bin'].lower():
            raise _err(UnsupportedSvdFeature, at,
                       f"{what} {t!r}: don't-care bits are not supported")
        return int(m['bin'], 2)
    return int(m['dec'], 10)


def _bool(text: str, at: str, what: str) -> bool:
    t = text.strip().lower()
    if t in ('true', '1'):
        return True
    if t in ('false', '0'):
        return False
    raise _err(SvdSchemaError, at, f'malformed boolean {text!r} in {what}')


def _lookup(table: Mapping, text: str, at: str, what: str):
    try:
        return table[text.strip()]
    except KeyError:
        raise _err(SvdSchemaError, at,
                   f'unknown {what} {text!r}') from None


# The importer

class _Props:
    """The register-property cascade: (value, level tag) per property."""

    __slots__ = ('values',)

    def __init__(self, values: dict):
        self.values = values

    def child(self, node: _Node, at: str) -> '_Props':
        values = dict(self.values)
        for key in _PROPS:
            text = node.text_of(key)
            if text is None:
                continue
            if key == 'access':
                value = _lookup(_ACCESS, text, at, 'access')
            else:
                value = _int(text, at, f'<{key}>')
            values[key] = (value, node.tag)
        return _Props(values)

    def get(self, key: str):
        return self.values.get(key, (None, None))


class _Importer:
    """The working state of one parse; discarded when it returns."""

    def __init__(self, origin: str, source_id: str, sha: str):
        self.origin = origin
        self.source_id = source_id
        self.sha = sha
        self.diags: list = []
        self.raw: dict = {}        # peripheral name -> raw node
        self.resolved: dict = {}   # peripheral name -> resolved node

    # Locators and diagnostics

    def at(self, node: _Node, path: str) -> str:
        return f'{self.origin}:{node.line}:{path}'

    def warn(self, code: str, at: str, message: str) -> None:
        self.diags.append(Diagnostic('warning', code, at, message))

    def prov(self, at: str) -> Provenance:
        return Provenance('svd', self.source_id, at, self.sha)

    def check(self, node: _Node, at: str, handled=frozenset()) -> None:
        """Warn about ignored or unknown children and attributes."""
        known = _KNOWN.get(node.tag, frozenset()) | handled
        silent = _SILENT.get(node.tag, frozenset())
        for c in node.children:
            if c.tag in known or c.tag in silent:
                continue
            if c.tag in _WARN_IGNORED:
                self.warn('SVD-IGNORED-ELEMENT', at,
                          f'<{c.tag}> is ignored (metadata, not modelled)')
            else:
                self.warn('SVD-UNKNOWN-ELEMENT', at,
                          f'unknown element <{c.tag}> in <{node.tag}> is '
                          'ignored')
        for name in node.attrib:
            if name == 'derivedFrom' and node.tag in _DERIVABLE:
                continue
            if node.tag == 'device' and (
                    name == 'schemaVersion' or name == 'xmlns' or
                    name.startswith('xmlns:') or
                    name.endswith(':noNamespaceSchemaLocation') or
                    name.endswith(':schemaLocation')):
                continue
            self.warn('SVD-UNKNOWN-ATTRIBUTE', at,
                      f'unknown attribute {name!r} on <{node.tag}> is '
                      'ignored')

    def req(self, node: _Node, tag: str, at: str) -> str:
        text = node.text_of(tag)
        if text is None or text == '':
            raise _err(SvdSchemaError, at,
                       f'<{node.tag}> has no required <{tag}>')
        return text

    # derivedFrom

    def derived_name(self, node: _Node, at: str) -> str | None:
        attr = node.attrib.get('derivedFrom')
        elem = node.text_of('derivedFrom')
        if attr is not None and elem is not None and \
                attr.strip() != elem.strip():
            raise _err(SvdSchemaError, at,
                       f'derivedFrom attribute {attr!r} and element '
                       f'{elem!r} disagree')
        ref = attr if attr is not None else elem
        if ref is not None and not ref.strip():
            raise _err(SvdSchemaError, at, 'empty derivedFrom')
        return None if ref is None else ref.strip()

    def resolve(self, node: _Node, scope: tuple, at: str,
                stack: tuple = ()) -> _Node:
        """``node`` with its ``derivedFrom`` chain resolved and merged."""
        ref = self.derived_name(node, at)
        if ref is None:
            return node
        if id(node) in stack:
            raise _err(NormalizeError, at,
                       f'derivedFrom cycle through {ref!r}')
        if len(stack) >= MAX_DERIVE_DEPTH:
            raise _err(NormalizeError, at,
                       f'derivedFrom chain deeper than {MAX_DERIVE_DEPTH}')
        stack = stack + (id(node),)
        if node.tag == 'peripheral':
            if ref not in self.raw:
                raise _err(NormalizeError, at,
                           f'derivedFrom peripheral {ref!r} not found')
            base = self.peripheral(ref, at, stack)
        else:
            found = self.find(ref, node, scope, at, stack)
            if found is None:
                raise _err(NormalizeError, at,
                           f'derivedFrom {node.tag} {ref!r} not found')
            target, tscope = found
            if target is node or id(target) in stack:
                raise _err(NormalizeError, at,
                           f'derivedFrom cycle through {ref!r}')
            base = self.resolve(target, tscope, at, stack)
        if base.depth >= MAX_DERIVE_DEPTH:
            raise _err(NormalizeError, at,
                       f'derivedFrom chain deeper than {MAX_DERIVE_DEPTH}')
        return self.merge(base, node, ref)

    def peripheral(self, name: str, at: str, stack: tuple = ()) -> _Node:
        """The resolved peripheral ``name`` (memoized for this call)."""
        if name not in self.resolved:
            raw = self.raw[name]
            self.resolved[name] = self.resolve(raw, (), at, stack)
        return self.resolved[name]

    @staticmethod
    def merge(base: _Node, local: _Node, ref: str) -> _Node:
        tags = {c.tag for c in local.children if c.tag != 'derivedFrom'}
        kept = [c for c in base.children
                if c.tag not in tags and c.tag != 'derivedFrom' and
                not (local.tag == 'peripheral' and c.tag == 'interrupt')]
        attrib = {k: v for k, v in base.attrib.items() if k != 'derivedFrom'}
        attrib.update((k, v) for k, v in local.attrib.items()
                      if k != 'derivedFrom')
        node = _Node(local.tag, attrib, local.line)
        node.children = kept + [c for c in local.children
                                if c.tag != 'derivedFrom']
        node.text = local.text
        node.derived = ref
        node.depth = base.depth + 1
        if local.tag == 'peripheral' and not local.all('interrupt'):
            node.dropped = len(base.all('interrupt'))
        return node

    @staticmethod
    def named(parent: _Node | None, tag: str, name: str) -> _Node | None:
        if parent is None:
            return None
        for c in parent.children:
            if c.tag == tag and c.text_of('name') == name:
                return c
        return None

    def find(self, ref: str, node: _Node, scope: tuple, at: str,
             stack: tuple):
        """Locate the raw base element of ``node``: (node, scope)."""
        kind = node.tag
        periph = scope[-1]
        if '.' in ref:
            return self.path(ref.split('.'), kind, periph, at, stack)
        if kind in ('register', 'cluster'):
            container = scope[0]
            hit = self.named(container, kind, ref)
            return None if hit is None else (hit, scope)
        if kind == 'field':
            reg = scope[0]
            hit = self.named(reg.child('fields'), 'field', ref)
            return None if hit is None else (hit, scope)
        # enumeratedValues: same field, same register, unique in peripheral
        fld, reg = scope[0], scope[1]
        hit = self.named(fld, kind, ref)
        if hit is not None:
            return hit, scope
        for f in (reg.child('fields') or _Node('fields', {}, 0)).children:
            hit = self.named(f, kind, ref)
            if hit is not None:
                return hit, (f, reg, periph)
        hits = []
        for r in self.iter_registers(periph.child('registers')):
            for f in (r.child('fields') or _Node('fields', {}, 0)).children:
                hit = self.named(f, kind, ref)
                if hit is not None:
                    hits.append((hit, (f, r, periph)))
        if len(hits) > 1:
            raise _err(NormalizeError, at,
                       f'derivedFrom enumeratedValues {ref!r} is ambiguous')
        return hits[0] if hits else None

    def iter_registers(self, container: _Node | None):
        if container is None:
            return
        for c in container.children:
            if c.tag == 'register':
                yield c
            elif c.tag == 'cluster':
                yield from self.iter_registers(c)

    def path(self, segs: list, kind: str, periph: _Node, at: str,
             stack: tuple):
        roots = []
        if len(segs) > 1 and segs[0] in self.raw:
            roots.append((self.peripheral(segs[0], at, stack), segs[1:]))
        roots.append((periph, segs))
        for root, rest in roots:
            hit = self.walk_path(root, rest, kind, at, stack)
            if hit is not None:
                return hit
        return None

    def walk_path(self, periph: _Node, segs: list, kind: str, at: str,
                  stack: tuple):
        container = periph.child('registers')
        i = 0
        while container is not None and i < len(segs):
            last = i == len(segs) - 1
            scope = (container, periph)
            if last and kind in ('register', 'cluster'):
                hit = self.named(container, kind, segs[i])
                return None if hit is None else (hit, scope)
            hit = self.named(container, 'cluster', segs[i])
            if hit is not None:
                container = self.resolve(hit, scope, at, stack)
                i += 1
                continue
            hit = self.named(container, 'register', segs[i])
            if hit is None or kind not in ('field', 'enumeratedValues'):
                return None
            reg = self.resolve(hit, scope, at, stack)
            rest = segs[i + 1:]
            fhit = self.named(reg.child('fields'), 'field', rest[0]) \
                if rest else None
            if fhit is None:
                return None
            if kind == 'field':
                return (fhit, (reg, periph)) if len(rest) == 1 else None
            if len(rest) != 2:
                return None
            fld = self.resolve(fhit, (reg, periph), at, stack)
            ehit = self.named(fld, kind, rest[1])
            return None if ehit is None else (ehit, (fld, reg, periph))
        return None

    # dim

    def dims(self, node: _Node, name: str, at: str):
        """
        The expansion of ``node``: ``(items, increment)`` with items
        ``[(position, expanded name, label)]``, or None without ``dim``.
        """
        dim_text = node.text_of('dim')
        if dim_text is None:
            if node.child('dimIncrement') is not None or \
                    node.child('dimIndex') is not None:
                raise _err(SvdSchemaError, at,
                           'dimIncrement/dimIndex without dim')
            if '%s' in name:
                raise _err(SvdSchemaError, at,
                           f'name {name!r} has a %s placeholder but no dim')
            return None
        dim = _int(dim_text, at, '<dim>')
        if dim < 1:
            raise _err(SvdSchemaError, at, f'dim {dim} must be at least 1')
        inc_text = node.text_of('dimIncrement')
        if inc_text is None and dim > 1:
            raise _err(NormalizeError, at,
                       f'dim {dim} without an explicit dimIncrement')
        inc = 0 if inc_text is None else _int(inc_text, at, '<dimIncrement>')
        index = node.text_of('dimIndex')
        labels = (self.dim_index(index, at) if index is not None
                  else [str(i) for i in range(dim)])
        if len(labels) != dim:
            raise _err(SvdSchemaError, at,
                       f'dimIndex has {len(labels)} entries for dim {dim}')
        if '%s' not in name:
            self.warn('SVD-DIM-NO-PLACEHOLDER', at,
                      f'{name!r} has dim {dim} but no %s placeholder; '
                      f'expanded as {name}[index]')
            names = [f'{name}[{lab}]' for lab in labels]
        else:
            names = [name.replace('%s', lab) for lab in labels]
        return list(zip(range(dim), names, labels)), inc

    @staticmethod
    def dim_index(text: str, at: str) -> list:
        t = text.strip()
        m = re.fullmatch(r'([0-9]+)\s*-\s*([0-9]+)', t)
        if m:
            lo, hi = int(m[1]), int(m[2])
            if hi < lo:
                raise _err(SvdSchemaError, at, f'bad dimIndex range {t!r}')
            return [str(i) for i in range(lo, hi + 1)]
        m = re.fullmatch(r'([A-Za-z])\s*-\s*([A-Za-z])', t)
        if m:
            lo, hi = ord(m[1]), ord(m[2])
            if hi < lo or m[1].isupper() != m[2].isupper():
                raise _err(SvdSchemaError, at, f'bad dimIndex range {t!r}')
            return [chr(c) for c in range(lo, hi + 1)]
        labels = [s.strip() for s in t.split(',')]
        for lab in labels:
            if not _LABEL.fullmatch(lab):
                raise _err(SvdSchemaError, at, f'bad dimIndex entry {lab!r}')
        return labels

    # The walk

    def run(self, root: _Node, default_endian: str | None) -> SvdImport:
        at = self.at(root, '/device')
        self.check(root, at)
        name = self.req(root, 'name', at)
        width = _int(self.req(root, 'width', at), at, '<width>')
        if width not in _WIDTHS:
            raise _err(UnsupportedSvdFeature, at,
                       f'device width {width} is not 8/16/32/64')
        aub = _int(self.req(root, 'addressUnitBits', at), at,
                   '<addressUnitBits>')
        if aub != 8:
            raise _err(UnsupportedSvdFeature, at,
                       f'addressUnitBits {aub} is not supported (only 8)')
        cpu = root.child('cpu')
        cpu_meta = {}
        stated = []
        if cpu is not None:
            cat = self.at(cpu, '/device/cpu')
            for c in cpu.children:
                if c.children:
                    self.warn('SVD-IGNORED-ELEMENT', cat,
                              f'<cpu>/<{c.tag}> is not recorded')
                else:
                    cpu_meta[c.tag] = c.text
            if not cpu.text_of('endian'):
                raise _err(SvdSchemaError, cat, '<cpu> has no <endian>')
            stated.append((cpu.text_of('endian'), cat))
        if root.text_of('endianness') is not None:
            stated.append((root.text_of('endianness'), at))
        for value, where in stated:
            if value in ('selectable', 'other'):
                raise _err(UnsupportedSvdFeature, where,
                           f'endian {value!r} is not supported')
            if value not in _ENDIANS:
                raise _err(SvdSchemaError, where,
                           f'unknown endian {value!r}')
        if len({v for v, _w in stated}) > 1:
            raise _err(SvdSchemaError, at,
                       '<cpu>/<endian> and <endianness> disagree')
        if stated:
            endian = stated[0][0]
        elif default_endian is not None:
            endian = default_endian
            self.warn('SVD-ENDIAN-CALLER', at,
                      f'the SVD states no endianness; {endian} supplied by '
                      'the caller (default_endian)')
        else:
            raise _err(SvdSchemaError, at,
                       'the SVD states no endianness (<cpu>/<endian>); pass '
                       'default_endian explicitly')
        device = SvdDevice(
            name=name, width=width, endian=endian, address_unit_bits=aub,
            version=root.text_of('version'),
            description=root.text_of('description'),
            vendor=root.text_of('vendor'),
            schema_version=root.attrib.get('schemaVersion'),
            cpu=cpu_meta)
        props = _Props({}).child(root, at)
        container = root.child('peripherals')
        if container is None:
            raise _err(SvdSchemaError, at, '<device> has no <peripherals>')
        self.check(container, at)
        order = []
        for p in container.all('peripheral'):
            pat = self.at(p, '/device/peripherals/peripheral')
            pname = self.req(p, 'name', pat)
            if pname in self.raw:
                raise _err(DuplicateNameError, pat,
                           f'duplicate peripheral {pname!r}')
            self.raw[pname] = p
            order.append(pname)
        peripherals = tuple(self.convert(n, device, props) for n in order)
        self.check_peripheral_overlap(peripherals)
        return SvdImport(device, peripherals, tuple(self.diags),
                         self.prov(f'{self.origin}:{root.line}:/device'))

    def convert(self, name: str, device: SvdDevice,
                props: _Props) -> SvdPeripheral:
        path = f'/device/peripherals/peripheral[{name}]'
        raw_at = self.at(self.raw[name], path)
        node = self.peripheral(name, raw_at)
        at = self.at(node, path)
        self.check(node, at)
        if node.child('dim') is not None:
            raise _err(UnsupportedSvdFeature, at,
                       'peripheral arrays (dim) are not supported')
        base = _int(self.req(node, 'baseAddress', at), at, '<baseAddress>')
        if base > _U64_MAX:
            raise _err(SchemaError, at, f'baseAddress {base:#x} exceeds '
                       '64 bits')
        pprops = props.child(node, at)
        blocks = []
        for b in node.all('addressBlock'):
            bat = self.at(b, path + '/addressBlock')
            self.check(b, bat)
            off = _int(self.req(b, 'offset', bat), bat, '<offset>')
            size = _int(self.req(b, 'size', bat), bat, '<size>')
            usage = self.req(b, 'usage', bat)
            if usage not in _USAGES:
                raise _err(SvdSchemaError, bat, f'unknown usage {usage!r}')
            if size == 0:
                raise _err(SvdSchemaError, bat, 'addressBlock size is 0')
            if base + off + size - 1 > _U64_MAX:
                raise _err(SchemaError, bat,
                           f'addressBlock {base:#x}+{off:#x}+{size:#x} '
                           'wraps the 64-bit address space')
            blocks.append(AddressBlock(base + off, size, usage))
        irqs = []
        for i in node.all('interrupt'):
            iat = self.at(i, path + '/interrupt')
            self.check(i, iat)
            iname = self.req(i, 'name', iat)
            value = _int(self.req(i, 'value', iat), iat, '<value>')
            same = [x for x in irqs if x.name == iname]
            if same and same[0].value == value:
                self.warn('SVD-DUPLICATE-INTERRUPT', iat,
                          f'interrupt {iname} ({value}) is listed twice; '
                          'the repeat is dropped')
                continue
            if same:
                raise _err(DuplicateNameError, iat,
                           f'interrupt {iname!r} declared with values '
                           f'{same[0].value} and {value}')
            irqs.append(SvdInterrupt(iname, value, i.text_of('description')))
        if node.dropped:
            self.warn('SVD-INTERRUPTS-NOT-INHERITED', at,
                      f'{name} declares no interrupt; the {node.dropped} '
                      f'interrupt(s) of {node.derived} are not inherited')
        alt = node.text_of('alternatePeripheral')
        if alt is not None:
            self.warn('SVD-ALTERNATE-PERIPHERAL', at,
                      f'{name} is an alternate of {alt}; the overlap is '
                      'allowed, an override selects one')
        regs: list = []
        alts: list = []
        container = node.child('registers')
        if container is not None:
            self.check(container, at)
            self.walk(container, (container, node), 0, (), (), pprops,
                      path + '/registers', regs, alts)
        alts = self.resolve_alternates(regs, alts)
        self.check_registers(name, base, blocks, regs, alts, at)
        prov = self.prov(at)
        block = RegisterBlock(id=f'{name}-block', peripheral=name,
                              endian=device.endian, width=device.width,
                              address_blocks=blocks,
                              registers=[r for r, _a in regs],
                              provenance=prov)
        return SvdPeripheral(
            name=name, base=base, registers=block, interrupts=irqs,
            alternates=[r for r, _t, _a in alts],
            description=node.text_of('description'),
            group_name=node.text_of('groupName'), derived_from=node.derived,
            alternate_of=alt, provenance=prov)

    def walk(self, container: _Node, scope: tuple, offset: int,
             cpath: tuple, aidx: tuple, props: _Props, path: str,
             regs: list, alts: list) -> None:
        for c in container.children:
            if c.tag == 'register':
                self.register(c, scope, offset, cpath, aidx, props, path,
                              regs, alts)
            elif c.tag == 'cluster':
                self.cluster(c, scope, offset, cpath, aidx, props, path,
                             regs, alts)

    def cluster(self, raw: _Node, scope: tuple, offset: int, cpath: tuple,
                aidx: tuple, props: _Props, path: str, regs: list,
                alts: list) -> None:
        rname = raw.text_of('name') or '?'
        rat = self.at(raw, f'{path}/cluster[{rname}]')
        node = self.resolve(raw, scope, rat)
        name = self.req(node, 'name', rat)
        cpath_s = f'{path}/cluster[{name}]'
        at = self.at(node, cpath_s)
        self.check(node, at)
        off = _int(self.req(node, 'addressOffset', at), at,
                   '<addressOffset>')
        cprops = props.child(node, at)
        expand = self.dims(node, name, at)
        items, inc = expand if expand else ([(None, name, None)], 0)
        for pos, cname, _label in items:
            index = aidx if pos is None else aidx + (pos,)
            coff = offset + off + (pos or 0) * inc
            if coff > _U64_MAX:
                raise _err(SchemaError, at, f'cluster {cname} offset '
                           f'{coff:#x} exceeds 64 bits')
            self.walk(node, (node, scope[-1]), coff, cpath + (cname,), index,
                      cprops, cpath_s, regs, alts)

    def register(self, raw: _Node, scope: tuple, offset: int, cpath: tuple,
                 aidx: tuple, props: _Props, path: str, regs: list,
                 alts: list) -> None:
        rname = raw.text_of('name') or '?'
        rat = self.at(raw, f'{path}/register[{rname}]')
        node = self.resolve(raw, scope, rat)
        name = self.req(node, 'name', rat)
        rpath = f'{path}/register[{name}]'
        at = self.at(node, rpath)
        self.check(node, at)
        off = _int(self.req(node, 'addressOffset', at), at,
                   '<addressOffset>')
        rprops = props.child(node, at)
        width, _lvl = rprops.get('size')
        if width is None or width == 0:
            raise _err(SvdSchemaError, at,
                       f'register {name} size does not resolve')
        if width not in _WIDTHS:
            raise _err(UnsupportedSvdFeature, at,
                       f'register {name} size {width} is not 8/16/32/64')
        full = (1 << width) - 1
        reset = self.reset_prop(rprops, 'resetValue', name, width, at)
        mask = self.reset_prop(rprops, 'resetMask', name, width, at)
        on_write = self.write_action(node, at)
        on_read = self.read_action(node, at)
        protos = self.fields(node, (node, scope[-1]), width, rpath)
        access, _lvl = rprops.get('access')
        if access is None:
            access = self.access_from_fields(name, protos, at)
        wc = node.child('writeConstraint')
        self.check_actions(access, on_read, on_write, wc is not None, at,
                           name)
        if wc is not None:
            self.write_constraint(wc, width, False, at)
            self.warn('SVD-WRITE-CONSTRAINT-DROPPED', at,
                      f'register-level writeConstraint of {name} is not '
                      'represented in the IR and is not enforced')
        fields = self.finish_fields(protos, access, on_read, on_write, width)
        self.check_hooks(access, on_read, on_write, at, name)
        expand = self.dims(node, name, at)
        items, inc = expand if expand else ([(None, name, None)], 0)
        alternate = node.child('alternateRegister') is not None or \
            node.child('alternateGroup') is not None
        for pos, ename, _label in items:
            roff = offset + off + (pos or 0) * inc
            if roff > _U64_MAX:
                raise _err(SchemaError, at, f'register {ename} offset '
                           f'{roff:#x} exceeds 64 bits')
            reg = Register(
                name=ename, offset=roff,
                width=width, access=access, reset=reset & full,
                reset_mask=mask & full, fields=fields,
                on_read=on_read or ReadAction.READ,
                on_write=on_write or WriteAction.MODIFY, cluster_path=cpath,
                array_index=aidx if pos is None else aidx + (pos,),
                provenance=self.prov(at))
            if alternate:
                # an empty <alternateRegister/> names nothing: like an
                # alternateGroup-only view (the overlap rule applies)
                target = node.text_of('alternateRegister') or None
                alts.append((reg, target, at, len(regs)))
            else:
                regs.append((reg, at))

    def reset_prop(self, props: _Props, key: str, name: str, width: int,
                   at: str) -> int:
        value, level = props.get(key)
        if value is None:
            raise _err(RegisterSchemaError, at,
                       f'register {name} has no resolved <{key}>; supply '
                       'it with an explicit override (OC5)')
        if level == 'register' and value >> width:
            raise _err(RegisterSchemaError, at,
                       f'register {name} {key} {value:#x} does not fit '
                       f'{width} bits')
        return value

    def write_action(self, node: _Node, at: str) -> WriteAction | None:
        text = node.text_of('modifiedWriteValues')
        return None if text is None else \
            _lookup(_WRITE_ACTION, text, at, 'modifiedWriteValues')

    def read_action(self, node: _Node, at: str) -> ReadAction | None:
        text = node.text_of('readAction')
        return None if text is None else \
            _lookup(_READ_ACTION, text, at, 'readAction')

    @staticmethod
    def check_actions(access: Access, on_read, on_write, has_wc: bool,
                      at: str, name: str) -> None:
        if access == Access.RO and on_write not in (None, WriteAction.MODIFY):
            raise _err(RegisterSchemaError, at,
                       f'{name}: modifiedWriteValues on a read-only element')
        if access == Access.RO and has_wc:
            raise _err(RegisterSchemaError, at,
                       f'{name}: writeConstraint on a read-only element')
        if access in (Access.WO, Access.WRITE_ONCE) and \
                on_read not in (None, ReadAction.READ):
            raise _err(RegisterSchemaError, at,
                       f'{name}: readAction on a write-only element')

    def check_hooks(self, access: Access, on_read, on_write, at: str,
                    name: str) -> None:
        if access in _ONCE:
            self.warn('SVD-ACCESS-NEEDS-HOOK', at,
                      f'{name}: access {access.value} needs a hook or '
                      'override (no Register API mask)')
        if on_write is not None and on_write not in _NATIVE_WRITE:
            self.warn('SVD-ACTION-NEEDS-HOOK', at,
                      f'{name}: write action {on_write.value} needs a hook '
                      'or override')
        if on_read is not None and on_read not in _NATIVE_READ:
            self.warn('SVD-ACTION-NEEDS-HOOK', at,
                      f'{name}: read action {on_read.value} needs a hook '
                      'or override')

    def access_from_fields(self, name: str, protos: list,
                           at: str) -> Access:
        found = {p['access'] for p in protos}
        if not protos or None in found:
            raise _err(RegisterSchemaError, at,
                       f'register {name} access does not resolve (no '
                       'cascade value and not every field states one)')
        if len(found) == 1:
            access = found.pop()
        elif found & _ONCE:
            raise _err(RegisterSchemaError, at,
                       f'register {name} access does not resolve: mixed '
                       'write-once field accesses')
        else:
            access = Access.RW
        self.warn('SVD-ACCESS-FROM-FIELDS', at,
                  f'register {name} has no access; {access.value} taken '
                  'from its fields')
        return access

    def write_constraint(self, node: _Node, width: int, has_enum: bool,
                         at: str) -> WriteConstraint | None:
        self.check(node, at)
        kinds = [c for c in node.children if c.tag in _KNOWN[node.tag]]
        if len(kinds) != 1:
            raise _err(SvdSchemaError, at,
                       'writeConstraint needs exactly one of writeAsRead, '
                       'useEnumeratedValues, range')
        c = kinds[0]
        if c.tag == 'range':
            self.check(c, at)
            lo = _int(self.req(c, 'minimum', at), at, '<minimum>')
            hi = _int(self.req(c, 'maximum', at), at, '<maximum>')
            if lo > hi or hi >> width:
                raise _err(SvdSchemaError, at,
                           f'bad writeConstraint range {lo}..{hi} for '
                           f'{width} bits')
            return WriteConstraint('range', lo, hi)
        if not _bool(c.text, at, f'<{c.tag}>'):
            return None
        if c.tag == 'writeAsRead':
            return WriteConstraint('write_as_read')
        if not has_enum:
            raise _err(RegisterSchemaError, at,
                       'useEnumeratedValues without enumeratedValues')
        return WriteConstraint('use_enumerated_values')

    def fields(self, reg: _Node, scope: tuple, width: int,
               rpath: str) -> list:
        """The expanded fields of ``reg`` with their explicit attributes."""
        container = reg.child('fields')
        protos: list = []
        if container is None:
            return protos
        self.check(container, self.at(container, rpath + '/fields'))
        for raw in container.all('field'):
            rname = raw.text_of('name') or '?'
            fpath = f'{rpath}/fields/field[{rname}]'
            node = self.resolve(raw, scope, self.at(raw, fpath))
            name = self.req(node, 'name', self.at(raw, fpath))
            fpath = f'{rpath}/fields/field[{name}]'
            at = self.at(node, fpath)
            self.check(node, at)
            lsb, fwidth = self.bit_range(node, at)
            access = node.text_of('access')
            access = None if access is None else \
                _lookup(_ACCESS, access, at, 'access')
            on_write = self.write_action(node, at)
            on_read = self.read_action(node, at)
            sets = node.all('enumeratedValues')
            if len(sets) > 1:
                raise _err(UnsupportedSvdFeature, at,
                           f'field {name} has {len(sets)} enumeratedValues '
                           'sets; one is supported')
            enum_node = None
            if sets:
                escope = (node, scope[0], scope[-1])
                eat = self.at(sets[0], fpath + '/enumeratedValues')
                enum_node = self.resolve(sets[0], escope, eat)
            wc_node = node.child('writeConstraint')
            expand = self.dims(node, name, at)
            items, inc = expand if expand else ([(None, name, None)], 0)
            for pos, ename, label in items:
                flsb = lsb + (pos or 0) * inc
                enum = None
                if enum_node is not None:
                    enum = self.enum_set(enum_node, ename, label, fwidth,
                                         self.at(enum_node,
                                                 fpath + '/enumeratedValues'))
                wc = None
                if wc_node is not None:
                    wc = self.write_constraint(wc_node, fwidth,
                                               enum is not None, at)
                    if wc is not None:
                        self.warn('SVD-WRITE-CONSTRAINT', at,
                                  f'field {ename}: writeConstraint '
                                  f'{wc.kind} is metadata; QEMU does not '
                                  'enforce it')
                protos.append({'name': ename, 'lsb': flsb, 'width': fwidth,
                               'access': access, 'on_read': on_read,
                               'on_write': on_write, 'enum': enum,
                               'wc': wc, 'at': at})
        names = set()
        used = 0
        for p in protos:
            if p['name'] in names:
                raise _err(DuplicateNameError, p['at'],
                           f'duplicate field {p["name"]!r}')
            names.add(p['name'])
            if p['width'] < 1 or p['lsb'] + p['width'] > width:
                raise _err(RegisterSchemaError, p['at'],
                           f'field {p["name"]} [{p["lsb"]}+{p["width"]}] '
                           f'outside the {width}-bit register')
            bits = ((1 << p['width']) - 1) << p['lsb']
            if used & bits:
                raise _err(RegisterConflictError, p['at'],
                           f'field {p["name"]} overlaps another field')
            used |= bits
        return protos

    def bit_range(self, node: _Node, at: str) -> tuple:
        styles = [s for s in (('bitOffset',), ('lsb', 'msb'), ('bitRange',))
                  if any(node.child(t) is not None for t in s)]
        if node.child('bitWidth') is not None and \
                ('bitOffset',) not in styles:
            styles.append(('bitWidth',))
        if len(styles) != 1:
            raise _err(SvdSchemaError, at,
                       'field needs exactly one of bitOffset/bitWidth, '
                       'lsb/msb, bitRange')
        style = styles[0]
        if style == ('bitOffset',):
            lsb = _int(node.text_of('bitOffset'), at, '<bitOffset>')
            wtext = node.text_of('bitWidth')
            if wtext is None:
                self.warn('SVD-FIELD-WIDTH-DEFAULT', at,
                          'field has no bitWidth; 1 bit (CMSIS default)')
                return lsb, 1
            return lsb, _int(wtext, at, '<bitWidth>')
        if style == ('lsb', 'msb'):
            lsb = _int(self.req(node, 'lsb', at), at, '<lsb>')
            msb = _int(self.req(node, 'msb', at), at, '<msb>')
        elif style == ('bitRange',):
            m = _BIT_RANGE.fullmatch(node.text_of('bitRange'))
            if m is None:
                raise _err(SvdSchemaError, at, 'malformed bitRange')
            msb, lsb = _int(m[1], at, 'bitRange'), _int(m[2], at, 'bitRange')
        else:
            raise _err(SvdSchemaError, at, 'bitWidth without bitOffset')
        if msb < lsb:
            raise _err(SvdSchemaError, at, f'msb {msb} below lsb {lsb}')
        return lsb, msb - lsb + 1

    def enum_set(self, node: _Node, field_name: str, label: str | None,
                 width: int, at: str) -> EnumSet:
        self.check(node, at)
        name = node.text_of('name') or field_name
        if label is not None:
            name = name.replace('%s', label)
        usage = node.text_of('usage') or 'read-write'
        if usage not in _ENUM_USAGES:
            raise _err(SvdSchemaError, at, f'unknown usage {usage!r}')
        values = []
        names = set()
        for v in node.all('enumeratedValue'):
            self.check(v, at)
            vname = self.req(v, 'name', at)
            if vname in names:
                raise _err(DuplicateNameError, at,
                           f'duplicate enumeratedValue {vname!r}')
            names.add(vname)
            text = v.text_of('value')
            default = v.text_of('isDefault')
            is_default = default is not None and \
                _bool(default, at, '<isDefault>')
            if (text is None) == (not is_default):
                raise _err(SvdSchemaError, at,
                           f'enumeratedValue {vname} needs exactly one of '
                           'value, isDefault')
            value = None
            if text is not None:
                value = _int(text, at, '<value>')
                if value >> width:
                    raise _err(SvdSchemaError, at,
                               f'enumeratedValue {vname} {value} does not '
                               f'fit {width} bits')
            values.append(EnumValue(vname, value, v.text_of('description'),
                                    is_default))
        if sum(v.is_default for v in values) > 1:
            raise _err(SvdSchemaError, at, 'more than one isDefault value')
        if not values:
            raise _err(SvdSchemaError, at, 'enumeratedValues has no values')
        return EnumSet(name, values, usage)

    def finish_fields(self, protos: list, access: Access, on_read,
                      on_write, width: int) -> tuple:
        out = []
        for p in protos:
            faccess = p['access'] or access
            self.check_actions(faccess, p['on_read'], p['on_write'],
                               p['wc'] is not None, p['at'], p['name'])
            fw = p['on_write']
            if fw is None:
                fw = WriteAction.MODIFY
                if on_write is not None and faccess != Access.RO:
                    fw = on_write
            fr = p['on_read']
            if fr is None:
                fr = ReadAction.READ
                if on_read is not None and \
                        faccess not in (Access.WO, Access.WRITE_ONCE):
                    fr = on_read
            # Inherited actions were reported on the register.
            self.check_hooks(p['access'] or Access.RW, p['on_read'],
                             p['on_write'], p['at'], p['name'])
            out.append(Field(name=p['name'], lsb=p['lsb'], width=p['width'],
                             access=faccess, on_read=fr, on_write=fw,
                             enum=p['enum'], write_constraint=p['wc']))
        return tuple(out)

    # Peripheral-level checks

    def resolve_alternates(self, regs: list, alts: list) -> list:
        """
        Sort the ``(reg, target, at, pos)`` alternates of one peripheral
        (``pos`` the register's place among ``regs``): an
        ``alternateRegister`` naming no register of the normal form in the
        same cluster is unresolved, so the register is no alternate view
        of anything: it joins ``regs`` at its document position with
        warning ``SVD-ALTERNATE-UNRESOLVED`` (the normal-form checks then
        apply to it).  Every other one stays an alternate, with warning
        ``SVD-ALTERNATE-REGISTER``.  Returns the ``(reg, target, at)``
        alternates left.
        """
        names = {(r.cluster_path, r.name) for r, _a in regs}
        kept, moved = [], []
        for reg, target, at, pos in alts:
            if target is not None and \
                    (reg.cluster_path, target) not in names:
                self.warn('SVD-ALTERNATE-UNRESOLVED', at,
                          f'alternateRegister {target!r} of {reg.name} '
                          'names no register; it is kept in the '
                          'normal-form block')
                moved.append((pos, reg, at))
                continue
            self.warn('SVD-ALTERNATE-REGISTER', at,
                      f'{reg.name} is an alternate view'
                      f'{" of " + target if target else ""}; kept out '
                      'of the normal-form block')
            kept.append((reg, target, at))
        for pos, reg, at in reversed(moved):
            regs.insert(pos, (reg, at))
        return kept

    @staticmethod
    def check_registers(name: str, base: int, blocks: list, regs: list,
                        alts: list, at: str) -> None:
        seen = {}
        for reg, rat in regs + [(r, a) for r, _t, a in alts]:
            key = (reg.cluster_path, reg.name)
            if key in seen:
                raise _err(DuplicateNameError, rat,
                           f'duplicate register {".".join(key[0] + (key[1],))}'
                           f' in {name}')
            seen[key] = reg
            start = base + reg.offset
            end = start + reg.width // 8
            if end - 1 > _U64_MAX:
                raise _err(SchemaError, rat,
                           f'register {reg.name} at {base:#x}+'
                           f'{reg.offset:#x} wraps the 64-bit address space')
            if blocks and not any(b.base <= start and end <= b.base + b.size
                                  for b in blocks):
                raise _err(SvdSchemaError, rat,
                           f'register {reg.name} [{start:#x}, {end:#x}) is '
                           f'outside the address blocks of {name}')
        def overlaps(a: Register, b: Register) -> bool:
            return a.offset < b.offset + b.width // 8 and \
                b.offset < a.offset + a.width // 8

        for reg, target, rat in alts:
            if target is not None:
                # resolve_alternates left only targets that exist
                hits = [r for r, _a in regs if r.name == target and
                        r.cluster_path == reg.cluster_path]
                if not overlaps(reg, hits[0]):
                    raise _err(SvdSchemaError, rat,
                               f'alternate {reg.name} at {reg.offset:#x} '
                               f'does not overlap {target} at '
                               f'{hits[0].offset:#x}')
            elif not any(overlaps(reg, r) for r, _a in regs):
                raise _err(SvdSchemaError, rat,
                           f'alternateGroup register {reg.name} at '
                           f'{reg.offset:#x} overlaps no register of the '
                           'normal form; an override must choose it')
        spans = sorted(((r.offset, r.offset + r.width // 8, r, a)
                        for r, a in regs), key=lambda t: (t[0], t[1]))
        end = None
        last = None
        for s, e, r, a in spans:
            if end is not None and s < end:
                raise _err(RegisterConflictError, a,
                           f'register {r.name} at {s:#x} overlaps '
                           f'{last.name} in {name}')
            if end is None or e > end:
                end, last = e, r

    def check_peripheral_overlap(self, peripherals: tuple) -> None:
        spans = []
        for p in peripherals:
            ranges = [(b.base, b.base + b.size) for b in p.address_blocks]
            spans += [(s, e, p) for s, e in (ranges or [(p.base, p.base + 1)])]
        spans.sort(key=lambda t: (t[0], t[1], t[2].name))
        bases = {}
        for p in peripherals:
            other = bases.setdefault(p.base, p)
            if other is not p and not self.alternates(p, other):
                raise _err(SvdSchemaError, p.provenance.location,
                           f'peripherals {other.name} and {p.name} share '
                           f'base {p.base:#x}')
        for i, (s0, e0, p0) in enumerate(spans):
            for s1, _e1, p1 in spans[i + 1:]:
                if s1 >= e0:
                    break
                if p1 is not p0 and not self.alternates(p0, p1):
                    raise _err(SvdSchemaError, p1.provenance.location,
                               f'address blocks of {p0.name} and {p1.name} '
                               f'overlap at {s1:#x}')

    @staticmethod
    def alternates(a: SvdPeripheral, b: SvdPeripheral) -> bool:
        return a.alternate_of == b.name or b.alternate_of == a.name


# Cross-check (section 3.2)

def expectations_from_dts(imported: 'DtsImport'
                          ) -> tuple[PeripheralExpectation, ...]:
    """
    Build the section 3.2 expectations from a `pyqemu.dts.DtsImport`.

    One `PeripheralExpectation` per enabled imported device that has a
    DTS ``reg``, in device order.  ``base``/``size`` come from the
    alias-applied `MMIOMapping` of the device's lowest sysbus region
    when the alias table mapped one (the `MMIOMapper` selected the
    ``dts:reg[N]`` entry), else from the first decoded DTS `RegRegion`.
    Each decoded interrupt becomes an `IRQExpectation` with its
    binding/SVD ``number`` and decoded ``controller`` id (already
    checked against any alias `IRQMapper.controller` at import).  The
    optional SVD ``name`` hint is left None.  ``svd_only`` and the
    SVD-side ``controller`` id stay caller (board) arguments of
    `cross_check`.  `ValueError` is raised when the selected
    `MMIOMapping` is container-relative (``container`` set): its base is
    a container offset, not an absolute address, and resolving it
    belongs to construct/override memory resolution (W4).
    """
    from .dts import DtsImport
    if not isinstance(imported, DtsImport):
        raise TypeError(
            f'expected a DtsImport, not {type(imported).__name__}')
    out = []
    for d in imported.machine.devices:
        if not d.enabled:
            continue
        if d.mmio:
            m = min(d.mmio, key=lambda x: x.region)
            if m.container is not None:
                raise ValueError(
                    f'devices.{d.id}: MMIO region {m.region} is mapped '
                    f'into container {m.container!r}; an absolute SVD '
                    'expectation base needs construct/override memory '
                    'resolution (W4)')
            base, size = m.base, m.size
        else:
            regs = imported.regs.get(d.id, ())
            if not regs:
                continue
            base, size = regs[0].base, regs[0].size
        irqs = tuple(
            IRQExpectation(x.number, controller=x.controller)
            for x in imported.interrupts.get(d.id, ()))
        out.append(PeripheralExpectation(d.id, base, size, irqs=irqs))
    return tuple(out)


def cross_check(imported: SvdImport,
                expectations: Collection[PeripheralExpectation], *,
                svd_only: bool | Collection[str] = False,
                controller: str | None = None) -> CrossCheckReport:
    """
    Join SVD peripherals to ``expectations`` by base address (R3).

    Per expectation, the SVD peripheral at the same ``base`` is its
    match; a name hint only produces a warning.  Raised as
    `ImportMismatchError` (an explicit L3 source choice is required):

    - an expectation whose base lies inside an SVD peripheral's extent
      at a different base, or whose ``name`` names an SVD peripheral at
      another base (base mismatch);
    - an SVD register outside the expected ``size`` window;
    - an expected IRQ number the matched SVD peripheral does not declare
      when it declares interrupts; an expected IRQ ``controller`` other
      than ``controller`` (the controller the SVD interrupt numbers
      belong to, e.g. the CPU's NVIC id) when both are given;
    - two expectations matching one SVD peripheral.

    Warnings: SVD extent smaller (``XCHK-SIZE-SMALLER``) or larger with
    every register inside (``XCHK-SIZE-LARGER``) than ``size``; name
    hint drift (``XCHK-NAME-DRIFT``); IRQ name drift
    (``XCHK-IRQ-NAME-DRIFT``); an expected IRQ on a peripheral the SVD
    gives no interrupts (``XCHK-IRQ-NOT-IN-SVD``); an SVD interrupt not
    expected (``XCHK-IRQ-UNEXPECTED``).

    An expectation with no SVD peripheral is normal and listed in
    ``dts_only``.  An SVD peripheral with no expectation is never
    created silently (OC9): it is listed in ``svd_unmatched`` with
    ``XCHK-SVD-UNMATCHED``, unless ``svd_only`` selects it explicitly
    (True for every unmatched peripheral, or a collection of names - a
    bare str is `TypeError`; an unknown or matched name is
    `UnknownReferenceError`), in which
    case it is listed in ``svd_only`` with ``XCHK-SVD-ONLY``.

    U24 builds the expectations from the DTS importer's ``reg`` and
    ``interrupts`` decoded through the alias table's `MMIOMapper` and
    `IRQMapper` (``controller`` from ``IRQMapper.controller``), and
    passes the board definition's explicit ``svd_only`` flag.
    """
    if isinstance(svd_only, str):
        raise TypeError('svd_only is True/False or a collection of '
                        'peripheral names, not a str')
    diags = []
    matches = []
    dts_only = []
    taken = {}
    for exp in expectations:
        at = f'expectation:{exp.id}'
        p = imported.at_base(exp.base)
        if p is None:
            for q in imported.peripherals:
                if q.base < exp.base < q.base + max(q.extent, 1) or \
                        (exp.name is not None and q.name == exp.name):
                    raise ImportMismatchError(
                        f'{at}: base {exp.base:#x} disagrees with SVD '
                        f'{q.name} at {q.base:#x}', at=at)
            dts_only.append(exp.id)
            continue
        if p.name in taken:
            raise ImportMismatchError(
                f'{at}: SVD {p.name} already matched by {taken[p.name]}',
                at=at)
        taken[p.name] = exp.id
        pat = p.provenance.location if p.provenance else p.name
        matches.append(CrossCheckMatch(exp.id, p.name, p.base))
        if exp.name is not None and exp.name.lower() != p.name.lower():
            diags.append(Diagnostic('warning', 'XCHK-NAME-DRIFT', pat,
                                    f'{exp.id} expects {exp.name}, SVD '
                                    f'names {p.name}'))
        if exp.size is not None:
            for r in p.registers.registers:
                if r.offset + r.width // 8 > exp.size:
                    raise ImportMismatchError(
                        f'{at}: SVD register {p.name}.{r.name} lies outside '
                        f'the {exp.size:#x}-byte window', at=at)
            if p.extent < exp.size:
                diags.append(Diagnostic(
                    'warning', 'XCHK-SIZE-SMALLER', pat,
                    f'SVD {p.name} spans {p.extent:#x}, {exp.id} expects '
                    f'{exp.size:#x}'))
            elif p.extent > exp.size:
                diags.append(Diagnostic(
                    'warning', 'XCHK-SIZE-LARGER', pat,
                    f'SVD {p.name} spans {p.extent:#x}, {exp.id} expects '
                    f'{exp.size:#x}; every register is inside'))
        seen = set()
        for irq in exp.irqs:
            if controller is not None and irq.controller is not None and \
                    irq.controller != controller:
                raise ImportMismatchError(
                    f'{at}: IRQ {irq.number} on controller '
                    f'{irq.controller}, SVD interrupts belong to '
                    f'{controller}', at=at)
            hit = [i for i in p.interrupts if i.value == irq.number]
            if not hit:
                if p.interrupts:
                    known = ', '.join(str(i.value) for i in p.interrupts)
                    raise ImportMismatchError(
                        f'{at}: IRQ {irq.number} is not an interrupt of SVD '
                        f'{p.name} ({known})', at=at)
                diags.append(Diagnostic(
                    'warning', 'XCHK-IRQ-NOT-IN-SVD', pat,
                    f'{exp.id} expects IRQ {irq.number}; SVD {p.name} '
                    'declares no interrupt'))
                continue
            seen.add(irq.number)
            if irq.name is not None and irq.name != hit[0].name:
                diags.append(Diagnostic(
                    'warning', 'XCHK-IRQ-NAME-DRIFT', pat,
                    f'IRQ {irq.number}: {exp.id} names {irq.name}, SVD '
                    f'names {hit[0].name}'))
        for i in p.interrupts:
            if exp.irqs and i.value not in seen:
                diags.append(Diagnostic(
                    'warning', 'XCHK-IRQ-UNEXPECTED', pat,
                    f'SVD {p.name} interrupt {i.name} ({i.value}) is not '
                    f'expected by {exp.id}'))
    unmatched = [p for p in imported.peripherals if p.name not in taken]
    if svd_only is True:
        chosen = {p.name for p in unmatched}
    elif svd_only is False:
        chosen = set()
    else:
        chosen = set(svd_only)
        names = {p.name for p in unmatched}
        for n in sorted(chosen - names):
            raise UnknownReferenceError(
                f'svd_only names {n!r}, not an unmatched SVD peripheral',
                at=imported.provenance.location)
    svd_unmatched = []
    selected = []
    for p in unmatched:
        pat = p.provenance.location if p.provenance else p.name
        if p.name in chosen:
            selected.append(p.name)
            diags.append(Diagnostic(
                'warning', 'XCHK-SVD-ONLY', pat,
                f'SVD-only peripheral {p.name} selected for svd_stub '
                'creation (explicit svd_only)'))
        else:
            svd_unmatched.append(p.name)
            diags.append(Diagnostic(
                'warning', 'XCHK-SVD-UNMATCHED', pat,
                f'SVD peripheral {p.name} has no topology node; not '
                'created (OC9)'))
    return CrossCheckReport(matches, dts_only, svd_unmatched, selected,
                            diags)
