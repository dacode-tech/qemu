# SPDX-License-Identifier: GPL-2.0-or-later
"""
pyqemu.dts: the DTS/DTB importer into the machine IR (E5 W2(b); D19, D63, D73).

Turns a `pyqemu.catalogue.DtbArtifact` (the cached output of ``cpp`` +
``dtc -@``, OC4/D19) into a partial `pyqemu.ir.MachineIR` plus typed
diagnostics.  Pure Python, standard library only: no pylibfdt, no new
dependency, no QEMU import.  The compiled DTB stays a first-class cached
output (`DtsImport.dtb`) reusable for direct boot; the importer never
re-reads the source DTS.

The FDT reader (`read_fdt`) parses a flattened device tree (header v16
or v17, memory-reservation block, structure and strings blocks) with
bounds, token, string, duplicate-sibling, phandle (0 and ``0xffffffff``
rejected) and nesting-depth (``MAX_FDT_DEPTH`` = 64) validation.  Any
malformed, truncated, too-deep or unsupported input raises
`DtsCompileError`; no IndexError, struct.error, ZeroDivisionError
or abort escapes.  It exposes paths, raw properties, decoded property
helpers, phandles, ``/memreserve/`` entries and ``/__symbols__`` labels.

The FDT writer (`write_fdt`) emits a version 17 blob from an `FdtTree`;
`FdtEditor` sets/deletes properties and adds/deletes nodes of a copy,
keeping every other node and property; `fixup_boot_fdt` applies the
direct-boot fixups (``/chosen`` bootargs and initrd range, the memory
node) that `pyqemu.construct` lowers a direct `BootSpec` with (D69).

What `import_dtb` builds (partial MachineIR)
=============================================

- ``cpus`` children with ``device_type = "cpu"`` -> ``DeviceNode`` with
  ``role="cpu"`` (``impl`` stays None unless the alias table supplies it).
- root ``memory`` nodes, ``reserved-memory`` children and
  ``/memreserve/`` entries -> `MemoryNode` ``kind="ram"``; reserved
  regions use priority 1 so they overlay main RAM without an
  equal-priority overlap.  A region's base must be a multiple of
  pyqemu's 4 KiB ``_REGION_ALIGN`` (the construct validator's RAM/ROM
  rule; not the target page size); its size is any positive int (U411).
  Memory nodes with an unaligned base are `DtsCompileError`;
  ``reserved-memory``/``/memreserve/`` entries with an unaligned base
  are skipped with ``DTS-RESERVED-UNALIGNED`` and ``no-map`` emits
  ``DTS-RESERVED-NOMAP``.
- ``reg`` translation through the parent ``#address-cells``/
  ``#size-cells`` and every ancestor's ``ranges`` table (absent or empty
  ``ranges`` is a 1:1 mapping; a zero-cell ``ranges`` entry count is
  `DtsCompileError`).  Translated regions are exposed in
  ``DtsImport.regs`` keyed by IR id; they populate `DeviceNode.mmio`
  only through an alias table `MMIOMapper`, because the sysbus region
  index belongs to the alias table/SVD (section 2.2).  A child of a
  bus with ``#size-cells = 0`` (I2C/SPI/MDIO ``reg = <addr>``) is
  accepted: its address-only reg is ignored with
  ``DTS-REG-ADDRESS-ONLY`` (bus placement and decoding into
  `DeviceNode.bus_address`, D43, stay W4/L3 bus work).
- interrupt decoding per interrupt controller: GICv2-family
  controllers only (``arm,gic-400``, ``arm,gic-v2``,
  ``arm,cortex-a{5,7,9,15}-gic``) with ``#interrupt-cells = <3>``.
  Cell 0 is 0 for SPI, 1 for PPI; cell 1 is the binding number (SPI
  index or PPI index); cell 2 is flags (bits [15:8] the PPI CPU mask).
  SPI decodes to controller line ``number`` (QEMU ``arm_gic`` external
  GPIO line 0 is GIC id 32); PPI decodes to the GICv2-specific
  partial-IR line ``1024 + number`` with the CPU mask preserved in
  `DecodedInterrupt.cpu_mask`; lowering those partial lines to QEMU
  per-CPU GPIO lines is W5 work (the partial IR carries the encoded
  line and mask).  ``DecodedInterrupt.number`` is the
  binding/SVD interrupt space (STM32MP1 USART1 = 37), while ``irq_id``
  is the architectural GIC id (32 + 37 = 69).  Decoded specifiers are
  exposed in ``DtsImport.interrupts`` and only become `IRQLink`s through
  an alias `IRQMapper` (the device output index is the alias's; a
  matching `IRQOutput` is declared on the node).  GICv3/GICv2M/generic
  controllers, malformed specifiers or a disabled (or disabled-ancestor)
  interrupt controller are handled as typed errors/skips;
  ``interrupt-parent`` is resolved by phandle and inherited from
  ancestors.
- clock phandles: a ``fixed-clock`` node becomes a `ClockNode` source
  (``clock-frequency`` in Hz); any other ``#clock-cells`` provider is
  referenced by device id and output name (``clock-output-names`` or
  ``clk<N>``).  Device ``clocks``/``clock-names`` populate ``clock_in``
  generically, and alias `ClockMapper`s select/rename inputs and add
  derived clocks for ``period_mul``/``period_div``.  Disabled clock
  providers (including those under a disabled ancestor) are skipped with
  ``DTS-CLOCK-DISABLED`` and never become a live `ClockNode` or a
  dangling `ClockRef`; unresolved or malformed clock references are
  `DtsCompileError`.  A CPU node's ``clocks`` property emits
  ``DTS-CPU-CLOCK`` and is not attached (a CPU takes no ``clock_in`` in
  the IR).
- `status` and `secure-status`: nodes disabled in both worlds are
  skipped with ``DTS-NODE-DISABLED``; a secure-only node (``status =
  "disabled"``, ``secure-status = "okay"``) is kept enabled with
  ``DTS-SECURE-ONLY`` because the partial IR has no per-view device
  assignment yet (section 5.5; the split is W4 board/ETZPC work); an
  NS-only node emits ``DTS-SECURE-DISABLED``.
- ``/chosen`` -> `BootSpec(mode="direct")`/`DirectBoot`: ``bootargs``
  becomes ``cmdline``; the DTB is named by `SourceRef` of the base DTS
  catalogue id; the prebuilt DTB itself is `DtsImport.dtb`.  DT does not
  carry host kernel/initrd paths: the direct schema needs a non-empty
  ``kernel``, so `BootSpec` is built only when the caller passes
  ``boot_kernel`` (``boot_initrd`` and ``entry_cpu`` are optional);
  otherwise ``DTS-BOOT-KERNEL-MISSING`` is emitted and ``machine.boot``
  stays None for L3/overrides to add.  An enabled ``/psci`` node's
  ``method`` (``smc``/``hvc``/``disabled``) is copied to
  ``psci_conduit``; an unknown method emits ``DTS-PSCI-METHOD`` and
  leaves it unset.
- Alias table application (exact ``compatible`` match, same ambiguity
  rules as `pyqemu.construct.resolve_aliases`; both normalize through
  the shared `pyqemu.ir._alias_table` helper so the importer keeps no
  duplicate and stays independent of the construct layer):
  impl/qom_type/python,
  literal and ``dts:[u32:|str:|bool:]<prop>`` props, hooks,
  `MMIOMapper`, `IRQMapper` and `ClockMapper`.  A bare ``dts:<prop>``
  decodes a single NUL-terminated printable-ASCII string as a str
  before the 4-byte cell (so ``"smc"`` is a str and 24000000 is a
  u32); explicit ``u32:``/``str:``/``bool:`` prefixes disambiguate.
  Per the schema 2.7 error policy, only an alias `IRQMapper.controller`
  expectation that disagrees with the decoded DTS is
  `ImportMismatchError`; malformed/unsupported mapper expressions and
  missing properties are `DtsCompileError`, and base/size disagreement
  is checked later by `pyqemu.svd.cross_check` (section 3.2).

Everything else (``impl`` without an alias, register maps, register
blocks, buses/DMA, views/secure worlds, ``chosen`` paths) stays partial
and is supplied by SVD, aliases or overrides.  Structural nodes
(``/aliases``, ``/__symbols__``, ``/__fixups__``,
``/__local_fixups__``, simple-bus containers) are traversed/skipped
by design: ``/aliases`` is a guest path-name table, not topology, so
it is not applied to IR node ids (the compiled DTB keeps it; W5 boot
DTB fixups if a consumer ever needs it).  Node ids are derived
deterministically from ``/__symbols__``
labels (when present) or the sanitized node name, with a numeric suffix
only on collision; `DtsImport.node_map` maps DTS path -> IR id.
"""

import dataclasses
import struct
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from .catalogue import DtbArtifact
from .ir import (AliasLookupError, BootSpec, ClockMapper,
                 ClockNode, ClockRef, DeviceNode, Diagnostic, DirectBoot,
                 DtsCompileError, FrozenMap, FrozenValue,
                 ImportMismatchError, InterruptController, IRQLink,
                 IRQMapper, IRQOutput, IRQRef, MemoryNode, MMIOMapper,
                 MMIOMapping,
                 MachineIR, Provenance, SourceRef, _alias_table)

__all__ = (
    'FDT_MAGIC', 'MAX_FDT_DEPTH', 'FdtEditor', 'FdtNode', 'FdtTree',
    'RegRegion', 'DecodedInterrupt', 'DtsImport', 'fixup_boot_fdt',
    'import_dtb', 'read_fdt', 'write_fdt',
)

FDT_MAGIC = b'\xd0\x0d\xfe\xed'
MAX_FDT_DEPTH = 64
_REGION_ALIGN = 4096
_GIC_PPI_LINE_BASE = 1024
_DTS_PROP_PREFIX = 'dts:'


def _align4(n: int) -> int:
    return (n + 3) & ~3


def _err(msg: str, at: str = '<fdt>') -> DtsCompileError:
    return DtsCompileError(msg, at=at)


# FDT reader (D63, D73: stdlib only)

@dataclass(frozen=True)
class FdtNode(FrozenValue):
    """One FDT node: path, raw properties, children and phandle."""

    name: str
    path: str
    properties: Mapping[str, bytes] = field(default_factory=FrozenMap)
    children: tuple['FdtNode', ...] = ()
    phandle: int | None = None

    def prop(self, name: str) -> bytes | None:
        """Raw property bytes, or None when absent."""
        return self.properties.get(name)

    def has_prop(self, name: str) -> bool:
        return name in self.properties

    def prop_u32(self, name: str) -> int | None:
        data = self.properties.get(name)
        if data is None:
            return None
        if len(data) != 4:
            raise _err(f'{name}: expected one u32 cell, got {len(data)} '
                       'bytes', self.path)
        return struct.unpack('>I', data)[0]

    def prop_u32s(self, name: str) -> tuple[int, ...] | None:
        data = self.properties.get(name)
        if data is None:
            return None
        if len(data) % 4:
            raise _err(f'{name}: length {len(data)} is not a cell multiple',
                       self.path)
        return struct.unpack(f'>{len(data) // 4}I', data)

    def prop_string(self, name: str) -> str | None:
        data = self.properties.get(name)
        if data is None:
            return None
        if not data.endswith(b'\x00'):
            raise _err(f'{name}: string property is not NUL-terminated',
                       self.path)
        raw = data[:-1]
        if b'\x00' in raw:
            raise _err(f'{name}: expected one string, got a string list',
                       self.path)
        try:
            return raw.decode('utf-8')
        except UnicodeDecodeError as e:
            raise _err(f'{name}: invalid UTF-8: {e}', self.path) from None

    def prop_strings(self, name: str) -> tuple[str, ...] | None:
        data = self.properties.get(name)
        if data is None:
            return None
        if data and not data.endswith(b'\x00'):
            raise _err(f'{name}: string list is not NUL-terminated',
                       self.path)
        parts = data.split(b'\x00')
        if parts and parts[-1] == b'':
            parts.pop()
        out = []
        for p in parts:
            try:
                out.append(p.decode('utf-8'))
            except UnicodeDecodeError as e:
                raise _err(f'{name}: invalid UTF-8: {e}', self.path) from None
        return tuple(out)

    def child(self, name: str) -> 'FdtNode | None':
        for c in self.children:
            if c.name == name:
                return c
        return None


@dataclass(frozen=True)
class FdtTree(FrozenValue):
    """A parsed flattened device tree."""

    root: FdtNode
    nodes: Mapping[str, FdtNode] = field(default_factory=FrozenMap)
    memreserve: tuple[tuple[int, int], ...] = ()
    symbols: Mapping[str, str] = field(default_factory=FrozenMap)
    boot_cpuid_phys: int = 0
    version: int = 17

    def node(self, path: str) -> FdtNode:
        """The node at ``path``; missing is KeyError."""
        return self.nodes[path]


class _RawNode:
    __slots__ = ('name', 'path', 'props', 'children')

    def __init__(self, name: str, path: str):
        self.name = name
        self.path = path
        self.props: dict[str, bytes] = {}
        self.children: list[_RawNode] = []


def _string_at(strings: bytes, off: int, at: str) -> str:
    if off < 0 or off >= len(strings):
        raise _err(f'property name offset {off} outside strings block '
                   f'({len(strings)} bytes)', at)
    end = strings.find(b'\x00', off)
    if end < 0:
        raise _err(f'property name at offset {off} is not NUL-terminated',
                   at)
    try:
        name = strings[off:end].decode('utf-8')
    except UnicodeDecodeError as e:
        raise _err(f'property name is not UTF-8: {e}', at) from None
    if not name:
        raise _err('empty property name', at)
    return name


def _check_range(off: int, size: int, total: int, what: str) -> None:
    if off < 0 or size < 0 or off > total or size > total - off:
        raise _err(f'{what} block [{off}, {off}+{size}) is outside the '
                   f'{total}-byte FDT')


def read_fdt(data: bytes) -> FdtTree:
    """
    Parse a flattened device tree (FDT/DTB) from ``data``.

    Raises `DtsCompileError` for a truncated, malformed, too-deep
    (over `MAX_FDT_DEPTH`), or unsupported FDT; never
    IndexError/struct.error.  Supports header versions 16 and 17 (what
    ``dtc -@`` emits).
    """
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError(f'FDT data must be bytes, not {type(data).__name__}')
    data = bytes(data)
    if len(data) < 36:
        raise _err(f'FDT is {len(data)} bytes, shorter than the header')
    if data[:4] != FDT_MAGIC:
        raise _err(f'bad FDT magic {data[:4].hex()}')
    (totalsize, off_struct, off_strings, off_rsv, version, last_comp,
     boot_cpuid) = struct.unpack('>7I', data[4:32])
    if version < 16 or version > 17:
        raise _err(f'unsupported FDT version {version} (supported 16, 17)')
    if last_comp > version or last_comp > 17:
        raise _err(f'invalid last_comp_version {last_comp} for version '
                   f'{version}')
    header = 36 if version == 16 else 40
    if len(data) < header:
        raise _err(f'FDT v{version} is {len(data)} bytes, shorter than the '
                   f'{header}-byte header')
    if totalsize < header:
        raise _err(f'totalsize {totalsize} is smaller than the header')
    if totalsize > len(data):
        raise _err(f'truncated FDT: totalsize {totalsize} exceeds '
                   f'{len(data)} bytes')
    if version >= 17:
        size_strings, size_struct = struct.unpack('>2I', data[32:40])
    else:
        size_strings = struct.unpack('>I', data[32:36])[0]
        size_struct = ((off_strings - off_struct)
                       if off_strings > off_struct
                       else totalsize - off_struct)
    if totalsize < len(data):
        data = data[:totalsize]
    # Blocks were shifted by the header offset before; validate.
    if off_struct < header or off_struct % 4:
        raise _err(f'structure block offset {off_struct} is invalid')
    if off_strings < header:
        raise _err(f'strings block offset {off_strings} is invalid')
    if off_rsv < header or off_rsv % 8:
        raise _err(f'memory-reservation block offset {off_rsv} is invalid')
    _check_range(off_struct, size_struct, totalsize, 'structure')
    _check_range(off_strings, size_strings, totalsize, 'strings')
    if off_rsv >= totalsize:
        raise _err(f'memory-reservation block offset {off_rsv} is outside '
                   f'the FDT')
    strings = data[off_strings:off_strings + size_strings]
    # Memory reservation map.
    rsv = []
    p = off_rsv
    while True:
        if p + 16 > totalsize:
            raise _err('memory-reservation block has no terminator')
        addr, size = struct.unpack('>2Q', data[p:p + 16])
        p += 16
        if addr == 0 and size == 0:
            break
        rsv.append((addr, size))
    blocks = [(off_rsv, p, 'memreserve'),
              (off_struct, off_struct + size_struct, 'structure'),
              (off_strings, off_strings + size_strings, 'strings')]
    for i, (a0, a1, n0) in enumerate(blocks):
        for b0, b1, n1 in blocks[i + 1:]:
            if a0 < b1 and b0 < a1:
                raise _err(f'{n0} and {n1} blocks overlap')
    # Structure block.
    cur = off_struct
    end = off_struct + size_struct
    depth = 0
    stack: list[_RawNode] = []
    root: _RawNode | None = None
    ended = False
    while cur < end:
        if cur + 4 > end:
            raise _err(f'truncated token at offset {cur}')
        (tok,) = struct.unpack('>I', data[cur:cur + 4])
        cur += 4
        if tok == 4:  # FDT_NOP
            continue
        if tok == 1:  # FDT_BEGIN_NODE
            if ended:
                raise _err('FDT_BEGIN_NODE after FDT_END')
            if depth == 0 and root is not None:
                raise _err('more than one root node')
            if depth >= MAX_FDT_DEPTH:
                raise _err(f'node depth exceeds the {MAX_FDT_DEPTH}-level '
                           'cap', stack[-1].path if stack else '/')
            z = data.find(b'\x00', cur, end)
            if z < 0:
                raise _err(f'node name at offset {cur} is not '
                           'NUL-terminated or truncated')
            raw = data[cur:z]
            try:
                name = raw.decode('utf-8')
            except UnicodeDecodeError as e:
                raise _err(f'invalid node name UTF-8: {e}') from None
            if not name and (depth != 0 or stack):
                raise _err('empty node name outside the root')
            if depth == 0 and name != '':
                raise _err(f'root node name must be empty, got {name!r}')
            if '/' in name:
                raise _err(f'node name {name!r} contains "/"')
            cur = _align4(z + 1)
            if cur > end:
                raise _err('node name padding runs past structure block')
            parent = stack[-1] if stack else None
            path = '/' if parent is None else (
                '/' + name if parent.path == '/' else
                parent.path + '/' + name)
            if parent is not None and any(c.name == name
                                          for c in parent.children):
                raise _err(f'duplicate child node {name!r} under '
                           f'{parent.path}', parent.path)
            node = _RawNode(name, path)
            if parent is None:
                root = node
            else:
                parent.children.append(node)
            stack.append(node)
            depth += 1
            continue
        if tok == 2:  # FDT_END_NODE
            if ended:
                raise _err('FDT_END_NODE after FDT_END')
            if depth == 0:
                raise _err('FDT_END_NODE with no open node')
            stack.pop()
            depth -= 1
            continue
        if tok == 3:  # FDT_PROP
            if ended or depth == 0:
                raise _err('FDT_PROP outside a node')
            if cur + 8 > end:
                raise _err(f'truncated FDT_PROP header at offset {cur}')
            plen, nameoff = struct.unpack('>2I', data[cur:cur + 8])
            cur += 8
            if plen > end - cur:
                raise _err(f'property data of {plen} bytes is truncated')
            pdata = data[cur:cur + plen]
            cur = _align4(cur + plen)
            if cur > end:
                raise _err('property padding runs past structure block')
            pname = _string_at(strings, nameoff, stack[-1].path)
            if pname in stack[-1].props:
                raise _err(f'duplicate property {pname!r}',
                           stack[-1].path)
            stack[-1].props[pname] = pdata
            continue
        if tok == 9:  # FDT_END
            if ended:
                raise _err('duplicate FDT_END')
            if depth != 0:
                raise _err(f'FDT_END with {depth} open node(s)')
            if root is None:
                raise _err('FDT_END before any root node')
            ended = True
            continue
        raise _err(f'unknown structure token {tok:#x}')
    if not ended:
        raise _err('structure block has no FDT_END')
    if depth != 0:
        raise _err(f'structure block ends with {depth} open node(s)')
    return _freeze_tree(root, tuple(rsv), boot_cpuid, version)


def _freeze_tree(root: _RawNode, rsv: tuple, boot_cpuid: int,
                 version: int) -> FdtTree:
    """
    The `FdtTree` of a raw node tree, with the phandle and
    ``/__symbols__`` validation of `read_fdt` (`DtsCompileError`).
    """

    def freeze(rn: _RawNode) -> FdtNode:
        phandle = None
        for pn in ('phandle', 'linux,phandle'):
            if pn in rn.props:
                pd = rn.props[pn]
                if len(pd) != 4:
                    raise _err(f'{pn}: expected one u32 cell',
                               rn.path)
                val = struct.unpack('>I', pd)[0]
                if val in (0, 0xffffffff):
                    raise _err(f'{pn}: phandle {val:#x} is invalid',
                               rn.path)
                if phandle is not None and phandle != val:
                    raise _err(f'{pn} {val} disagrees with phandle '
                               f'{phandle}', rn.path)
                phandle = val
        return FdtNode(rn.name, rn.path, FrozenMap(rn.props),
                       tuple(freeze(c) for c in rn.children), phandle)

    root_node = freeze(root)
    nodes: dict[str, FdtNode] = {}

    def collect(n: FdtNode) -> None:
        nodes[n.path] = n
        for c in n.children:
            collect(c)

    collect(root_node)
    phandles: dict[int, str] = {}
    for n in nodes.values():
        if n.phandle is not None:
            if n.phandle in phandles:
                raise _err(f'phandle {n.phandle} repeated at '
                           f'{phandles[n.phandle]} and {n.path}', n.path)
            phandles[n.phandle] = n.path
    symbols: dict[str, str] = {}
    sym = root_node.child('__symbols__')
    if sym is not None:
        for label, raw in sym.properties.items():
            if not raw.endswith(b'\x00'):
                raise _err(f'__symbols__/{label} is not a string', sym.path)
            try:
                target = raw[:-1].decode('utf-8')
            except UnicodeDecodeError as e:
                raise _err(f'__symbols__/{label}: invalid UTF-8: {e}',
                           sym.path) from None
            if b'\x00' in raw[:-1]:
                raise _err(f'__symbols__/{label}: expected one path',
                           sym.path)
            if target not in nodes:
                raise _err(f'__symbols__/{label} names missing node '
                           f'{target!r}', sym.path)
            symbols[label] = target
    return FdtTree(root_node, FrozenMap(nodes),
                   tuple(rsv), FrozenMap(symbols), boot_cpuid, version)


# FDT writer and editor (D69, D73: stdlib only)

_FDT_HEADER_V17 = 40


def write_fdt(tree: FdtTree) -> bytes:
    """
    The flattened device tree (header version 17, last compatible
    version 16) of ``tree``: the memory-reservation block, the structure
    block (each node's properties in order, then its children) and the
    strings block (each property name once, in first-use order).
    `read_fdt` of the result is ``tree`` again (``write_fdt`` of a
    parsed FDT round-trips its nodes, properties, reservations and boot
    CPU; NOPs and the string table's layout are not kept).
    """
    if not isinstance(tree, FdtTree):
        raise TypeError(f'not an FdtTree: {type(tree).__name__}')
    strings = bytearray()
    offsets: dict[str, int] = {}
    struct_blk = bytearray()

    def pad() -> None:
        struct_blk.extend(b'\x00' * (_align4(len(struct_blk)) -
                                     len(struct_blk)))

    def emit(node: FdtNode) -> None:
        struct_blk.extend(struct.pack('>I', 1))
        struct_blk.extend(node.name.encode('utf-8') + b'\x00')
        pad()
        for name, value in node.properties.items():
            if name not in offsets:
                offsets[name] = len(strings)
                strings.extend(name.encode('utf-8') + b'\x00')
            struct_blk.extend(struct.pack('>3I', 3, len(value),
                                          offsets[name]))
            struct_blk.extend(value)
            pad()
        for c in node.children:
            emit(c)
        struct_blk.extend(struct.pack('>I', 2))

    emit(tree.root)
    struct_blk.extend(struct.pack('>I', 9))
    rsv = b''.join(struct.pack('>2Q', a, n) for a, n in tree.memreserve)
    rsv += b'\x00' * 16
    off_rsv = _FDT_HEADER_V17
    off_struct = off_rsv + len(rsv)
    off_strings = off_struct + len(struct_blk)
    total = off_strings + len(strings)
    header = FDT_MAGIC + struct.pack(
        '>9I', total, off_struct, off_strings, off_rsv, 17, 16,
        tree.boot_cpuid_phys, len(strings), len(struct_blk))
    return header + rsv + bytes(struct_blk) + bytes(strings)


def _thaw(node: FdtNode) -> _RawNode:
    rn = _RawNode(node.name, node.path)
    rn.props = dict(node.properties)
    rn.children = [_thaw(c) for c in node.children]
    return rn


def _check_name(name: Any, what: str) -> None:
    if not isinstance(name, str) or not name or '\x00' in name or \
            '/' in name:
        raise _err(f'bad {what} {name!r}: a non-empty str without NUL or '
                   '"/"')


class FdtEditor:
    """
    Edit a copy of an `FdtTree` (D69): set and delete properties, add
    and delete nodes, then `tree` freezes the result with the checks of
    `read_fdt` (phandles, ``/__symbols__``).  Every node and property
    that is not edited keeps its value and order.  Paths are absolute
    (``/chosen``); a missing node is `DtsCompileError`.  Not shared:
    one editor per edit, the source tree is not changed.
    """

    def __init__(self, tree: FdtTree):
        if not isinstance(tree, FdtTree):
            raise TypeError(f'not an FdtTree: {type(tree).__name__}')
        self._root = _thaw(tree.root)
        self._rsv = tree.memreserve
        self._cpu = tree.boot_cpuid_phys
        self._version = tree.version

    @staticmethod
    def _check_path(path: Any) -> None:
        if not isinstance(path, str) or not path.startswith('/'):
            raise _err(f'bad node path {path!r}: absolute paths only')

    def _find(self, path: str) -> _RawNode | None:
        self._check_path(path)
        cur = self._root
        for part in path.split('/')[1:]:
            if part == '' and cur is self._root and path == '/':
                return cur
            cur = next((c for c in cur.children if c.name == part), None)
            if cur is None:
                return None
        return cur

    def _node(self, path: str) -> _RawNode:
        n = self._find(path)
        if n is None:
            raise _err(f'no node {path}', path)
        return n

    def has_node(self, path: str) -> bool:
        return self._find(path) is not None

    def children(self, path: str) -> tuple[str, ...]:
        """The names of the children of the node at ``path``."""
        return tuple(c.name for c in self._node(path).children)

    def prop(self, path: str, name: str) -> bytes | None:
        return self._node(path).props.get(name)

    def set_prop(self, path: str, name: str, value: bytes) -> None:
        """Set (add or replace, in place) property ``name``."""
        _check_name(name, 'property name')
        if not isinstance(value, (bytes, bytearray)):
            raise TypeError('a property value is bytes')
        self._node(path).props[name] = bytes(value)

    def del_prop(self, path: str, name: str) -> bool:
        """Delete property ``name``; whether it existed."""
        return self._node(path).props.pop(name, None) is not None

    def add_node(self, path: str) -> None:
        """Add an empty node as the last child of its parent."""
        self._check_path(path)
        parent, _, name = path.rpartition('/')
        _check_name(name, 'node name')
        pn = self._node(parent or '/')
        if any(c.name == name for c in pn.children):
            raise _err(f'node {path} exists', path)
        pn.children.append(_RawNode(name, path))

    def del_node(self, path: str) -> bool:
        """
        Delete the node at ``path`` and its subtree (not the root);
        whether it existed.  ``/__symbols__`` labels of the deleted
        nodes go with them.
        """
        self._check_path(path)
        parent, _, name = path.rpartition('/')
        if not name:
            raise _err('the root node cannot be deleted', path)
        pn = self._find(parent or '/')
        if pn is None:
            return False
        kept = [c for c in pn.children if c.name != name]
        if len(kept) == len(pn.children):
            return False
        pn.children = kept
        sym = next((c for c in self._root.children
                    if c.name == '__symbols__'), None)
        if sym is not None:
            for label, raw in list(sym.props.items()):
                target = raw.rstrip(b'\x00').decode('utf-8', 'replace')
                if target == path or target.startswith(path + '/'):
                    del sym.props[label]
        return True

    def tree(self) -> FdtTree:
        """The edited tree (`DtsCompileError` if it is not valid)."""

        def repath(rn: _RawNode, path: str) -> None:
            rn.path = path
            for c in rn.children:
                repath(c, ('' if path == '/' else path) + '/' + c.name)
        repath(self._root, '/')
        return _freeze_tree(self._root, self._rsv, self._cpu, self._version)


def _cells_value(value: int, cells: int, what: str, at: str) -> bytes:
    if not 0 <= value < (1 << (32 * cells)):
        raise _err(f'{what} {value:#x} does not fit {cells} cell(s)', at)
    return value.to_bytes(4 * cells, 'big')


def fixup_boot_fdt(tree: FdtTree, *,
                   memory: tuple[int, int] | None = None,
                   cmdline: str | None = None,
                   initrd: tuple[int, int] | None = None) -> FdtTree:
    """
    The direct-boot fixups of a DTB (D69; the subset of hw/arm/boot.c's
    arm_load_dtb()).  ``memory`` (base, size): every root ``memory`` or
    ``memory@...`` node is deleted and one ``memory@<base>`` node with
    ``device_type = "memory"`` and that ``reg`` is added, in the root's
    ``#address-cells``/``#size-cells`` (both must be present and not
    zero).  ``cmdline`` (None leaves it): ``/chosen/bootargs``.
    ``initrd`` (start, size): ``/chosen/linux,initrd-start`` and
    ``linux,initrd-end`` in ``#address-cells``; None deletes stale ones
    so that the kernel does not take a range it was not given.
    ``/chosen`` is added if absent.  Everything else is kept.
    `DtsCompileError` for a value that does not fit its cells.
    """
    root = tree.root
    acells = root.prop_u32('#address-cells')
    scells = root.prop_u32('#size-cells')
    if not acells or not scells or acells > 2 or scells > 2:
        raise _err('the root needs #address-cells and #size-cells of 1 '
                   'or 2', '/')
    ed = FdtEditor(tree)
    if memory is not None:
        base, size = memory
        reg = (_cells_value(base, acells, 'memory base', '/memory') +
               _cells_value(size, scells, 'memory size', '/memory'))
        for name in ed.children('/'):
            if name == 'memory' or name.startswith('memory@'):
                ed.del_node('/' + name)
        path = f'/memory@{base:x}'
        ed.add_node(path)
        ed.set_prop(path, 'device_type', b'memory\x00')
        ed.set_prop(path, 'reg', reg)
    if not ed.has_node('/chosen'):
        ed.add_node('/chosen')
    if cmdline is not None:
        ed.set_prop('/chosen', 'bootargs', cmdline.encode('utf-8') + b'\x00')
    if initrd is None:
        ed.del_prop('/chosen', 'linux,initrd-start')
        ed.del_prop('/chosen', 'linux,initrd-end')
    else:
        start, size = initrd
        ed.set_prop('/chosen', 'linux,initrd-start',
                    _cells_value(start, acells, 'initrd start', '/chosen'))
        ed.set_prop('/chosen', 'linux,initrd-end',
                    _cells_value(start + size, acells, 'initrd end',
                                 '/chosen'))
    return ed.tree()


# Decoded DTS metadata

@dataclass(frozen=True)
class RegRegion(FrozenValue):
    """One translated ``reg`` entry (guest physical base and size)."""

    base: int
    size: int


@dataclass(frozen=True)
class DecodedInterrupt(FrozenValue):
    """
    One decoded interrupt specifier (GICv2 3-cell binding).

    ``number`` is the raw binding cell 1: the SPI index for SPI (QEMU
    ``arm_gic`` external GPIO line 0 is GIC interrupt id 32) or the PPI
    index for PPI.  It is the space ST's STM32MP1 SVD interrupt values
    and ``svd.IRQExpectation.number`` use (e.g. USART1 = 37, not the
    architectural id 69).  ``irq_id`` is the architectural GIC interrupt
    id (``32 + number`` for SPI, ``16 + number`` for PPI).  ``line`` is
    the partial-IR controller input line (SPI: ``number``; PPI:
    ``1024 + number``, GICv2-specific); ``cpu_mask`` is the PPI CPU mask
    from flags bits [15:8].
    """

    kind: Literal['spi', 'ppi']
    number: int
    irq_id: int
    flags: int
    cpu_mask: int | None
    controller: str
    line: int


@dataclass(frozen=True)
class DtsImport(FrozenValue):
    """
    The DTS importer result: partial `MachineIR`, cached `DtbArtifact`,
    node map and diagnostics, plus the decoded regs/interrupts metadata
    used for SVD cross-check expectations.
    """

    machine: MachineIR
    dtb: DtbArtifact
    node_map: Mapping[str, str] = field(default_factory=FrozenMap)
    diagnostics: tuple[Diagnostic, ...] = ()
    regs: Mapping[str, tuple[RegRegion, ...]] = \
        field(default_factory=FrozenMap)
    interrupts: Mapping[str, tuple[DecodedInterrupt, ...]] = \
        field(default_factory=FrozenMap)


# Importer

def _ascii_alnum(ch: str) -> bool:
    return ('A' <= ch <= 'Z') or ('a' <= ch <= 'z') or \
        ('0' <= ch <= '9')


def _sanitize(text: str) -> str:
    out = []
    for ch in text:
        if _ascii_alnum(ch) or ch in '_.-':
            out.append(ch)
        else:
            out.append('_')
    s = ''.join(out).strip('.')
    return s or 'node'


class _Ids:
    def __init__(self) -> None:
        self.used: set[str] = set()

    def alloc(self, base: str) -> str:
        base = _sanitize(base)
        cand, n = base, 2
        while cand in self.used:
            cand = f'{base}_{n}'
            n += 1
        self.used.add(cand)
        return cand


def _cells(node: FdtNode, name: str, default: int,
           at: str | None = None) -> int:
    val = node.prop_u32(name)
    if val is None:
        return default
    if val < 0 or val > 2:
        raise _err(f'{name} = {val} is unsupported (only 0..2 cells)',
                   at or node.path)
    return val


def _split_cells(data: bytes, addr_cells: int, size_cells: int,
                 what: str, at: str) -> list[tuple[int, int]]:
    n = addr_cells + size_cells
    if n <= 0 or len(data) % (4 * n):
        raise _err(f'{what}: length {len(data)} is not {n} cells per entry',
                   at)
    out = []
    for i in range(0, len(data), 4 * n):
        p = i
        base = 0
        for _ in range(addr_cells):
            base = (base << 32) | struct.unpack('>I', data[p:p + 4])[0]
            p += 4
        size = 0
        for _ in range(size_cells):
            size = (size << 32) | struct.unpack('>I', data[p:p + 4])[0]
            p += 4
        if base >> 64 or size >> 64:
            raise _err(f'{what}: address or size exceeds 64 bits', at)
        out.append((base, size))
    return out


def _translate(tree: FdtTree, parent: FdtNode, entries: list[tuple[int, int]],
               at: str) -> list[tuple[int, int]]:
    """Translate child reg entries up to the root through ``ranges``."""
    cur_parent = parent
    cur = list(entries)
    while cur_parent.path != '/':
        ranges = cur_parent.prop('ranges')
        if ranges is None or len(ranges) == 0:
            if ranges is None:
                # absent ranges: 1:1 (most simple buses)
                cur_parent = _parent_of(tree, cur_parent)
                continue
            cur_parent = _parent_of(tree, cur_parent)
            continue
        p = _parent_of(tree, cur_parent)
        child_ac = _cells(cur_parent, '#address-cells', 2)
        parent_ac = _cells(p, '#address-cells', 2)
        child_sc = _cells(cur_parent, '#size-cells', 1)
        n = child_ac + parent_ac + child_sc
        if n <= 0 or len(ranges) % (4 * n):
            raise _err(f'ranges: length {len(ranges)} is not {n} cells per '
                       'entry', cur_parent.path)
        table = []
        for i in range(0, len(ranges), 4 * n):
            q = i
            ca = pa = cs = 0
            for _ in range(child_ac):
                ca = (ca << 32) | struct.unpack('>I', ranges[q:q + 4])[0]
                q += 4
            for _ in range(parent_ac):
                pa = (pa << 32) | struct.unpack('>I', ranges[q:q + 4])[0]
                q += 4
            for _ in range(child_sc):
                cs = (cs << 32) | struct.unpack('>I', ranges[q:q + 4])[0]
                q += 4
            table.append((ca, pa, cs))
        new = []
        for base, size in cur:
            hit = None
            for ca, pa, cs in table:
                if ca <= base and base + size <= ca + cs:
                    hit = pa + (base - ca)
                    break
            if hit is None:
                raise _err(f'reg {base:#x}+{size:#x} is not covered by the '
                           f'ranges of {cur_parent.path}', at)
            new.append((hit, size))
        cur = new
        cur_parent = p
    return cur


def _parent_of(tree: FdtTree, node: FdtNode) -> FdtNode:
    if node.path == '/':
        return node
    parent_path = node.path.rsplit('/', 1)[0] or '/'
    return tree.nodes[parent_path]


def _strings_prop(node: FdtNode, name: str) -> tuple[str, ...]:
    vals = node.prop_strings(name)
    if vals is None:
        return ()
    return tuple(v for v in vals if v != '')


_GIC_V2_COMPATIBLES = frozenset((
    'arm,gic-400', 'arm,gic-v2', 'arm,cortex-a15-gic',
    'arm,cortex-a9-gic', 'arm,cortex-a7-gic', 'arm,cortex-a5-gic',
))


def _is_gic(compatible: tuple[str, ...]) -> bool:
    """Whether ``compatible`` is a GICv2-family controller (3-cell)."""
    return any(c in _GIC_V2_COMPATIBLES for c in compatible)


class _Importer:
    def __init__(self, dtb: DtbArtifact, aliases: Any, *,
                 name: str | None, target: str,
                 boot_kernel: str | None, boot_initrd: str | None,
                 entry_cpu: str | None) -> None:
        if not isinstance(dtb, DtbArtifact):
            raise TypeError(f'dtb must be a DtbArtifact, not '
                            f'{type(dtb).__name__}')
        self.dtb = dtb
        self.tree = read_fdt(dtb.data)
        self.prov = dtb.provenance()
        self.base_source = self.prov.source_id
        self.aliases = _alias_table(aliases)
        self.name = name or self._default_name()
        self.target = target
        self.boot_kernel = boot_kernel
        self.boot_initrd = boot_initrd
        self.entry_cpu = entry_cpu
        self.ids = _Ids()
        self.node_map: dict[str, str] = {}
        self.diags: list[Diagnostic] = []
        self.regs: dict[str, tuple[RegRegion, ...]] = {}
        self.interrupts: dict[str, tuple[DecodedInterrupt, ...]] = {}
        self.devices: list[DeviceNode] = []
        self.memory: list[MemoryNode] = []
        self.clocks: list[ClockNode] = []
        self.controllers: list[InterruptController] = []
        self.irq_links: list[IRQLink] = []
        self.boot: BootSpec | None = None
        self._ctl_lines: dict[str, int] = {}
        self._fixed_clock_ids: dict[str, str] = {}

    def _default_name(self) -> str:
        model = self.tree.root.prop_string('model')
        return _sanitize(model) if model else _sanitize(self.base_source)

    def prov_at(self, path: str) -> Provenance:
        return Provenance('dts', self.prov.source_id, path,
                          catalog_sha256=self.prov.catalog_sha256)

    def warn(self, code: str, at: str, msg: str) -> None:
        self.diags.append(Diagnostic('warning', code, at, msg))

    @staticmethod
    def _is_aligned(base: int) -> bool:
        # the IR's RAM/ROM rule: the base only, any size > 0 (U411)
        return base % _REGION_ALIGN == 0

    def _status(self, node: FdtNode) -> tuple[bool, bool, bool]:
        st = node.prop_string('status')
        sec = node.prop_string('secure-status')
        ns = st is None or st in ('okay', 'ok')
        if sec is None:
            return ns, ns, False
        se = sec in ('okay', 'ok')
        return ns, se, True

    def _effective_built(self, node: FdtNode) -> bool:
        cur = node
        while True:
            ns_ok, sec_ok, _ = self._status(cur)
            if not ns_ok and not sec_ok:
                return False
            if cur.path == '/':
                return True
            cur = _parent_of(self.tree, cur)

    def _built(self, node: FdtNode) -> bool:
        ns, se, has_sec = self._status(node)
        if not ns and not se:
            self.warn('DTS-NODE-DISABLED', node.path,
                      f'{node.path}: disabled in both worlds (status='
                      f'{node.prop_string("status")!r}); not built')
            return False
        if se and not ns:
            self.warn('DTS-SECURE-ONLY', node.path,
                      f'{node.path}: secure-only (status="disabled", '
                      'secure-status="okay"); kept enabled because the '
                      'partial IR has no secure view assignment yet')
        elif ns and has_sec and not se:
            self.warn('DTS-SECURE-DISABLED', node.path,
                      f'{node.path}: non-secure only '
                      '(secure-status disabled)')
        return True

    def _id_for(self, node: FdtNode) -> str:
        existing = self.node_map.get(node.path)
        if existing is not None:
            return existing
        labels = [lab for lab, path in self.tree.symbols.items()
                  if path == node.path]
        base = _sanitize(labels[0]) if labels else _sanitize(node.name)
        ident = self.ids.alloc(base)
        self.node_map[node.path] = ident
        return ident

    def _decode_reg(self, node: FdtNode, parent: FdtNode,
                    what: str | None = None,
                    allow_address_only: bool = False) -> list[RegRegion]:
        raw = node.prop('reg')
        if raw is None:
            return []
        if len(raw) == 0:
            raise _err(f'{what or node.path}: reg property is empty',
                       node.path)
        addr_c = _cells(parent, '#address-cells', 2, what or node.path)
        size_c = _cells(parent, '#size-cells', 1, what or node.path)
        if addr_c == 0:
            raise _err(f'{what or node.path}: #address-cells 0 cannot '
                       'describe reg', parent.path)
        if size_c == 0:
            if not allow_address_only:
                raise _err(f'{what or node.path}: #size-cells 0 cannot '
                           'describe reg size', parent.path)
            if len(raw) % (4 * addr_c):
                raise _err(f'reg: length {len(raw)} is not {addr_c} '
                           'address cell(s) per entry', node.path)
            return []
        try:
            entries = _split_cells(raw, addr_c, size_c,
                                   what or node.path, node.path)
        except struct.error as e:
            raise _err(f'reg: {e}', node.path) from None
        translated = _translate(self.tree, parent, entries,
                                what or node.path)
        out = []
        for base, size in translated:
            if size == 0:
                raise _err(f'reg: zero-sized entry {base:#x}', node.path)
            out.append(RegRegion(base, size))
        return out

    def _decode_interrupts(self, node: FdtNode, parent_phandle: int | None,
                           phandles: Mapping[int, FdtNode],
                           controllers: dict[str, str]) -> \
            tuple[list[DecodedInterrupt], int | None]:
        ip = node.prop_u32('interrupt-parent')
        if ip is None:
            ip = parent_phandle
        if node.has_prop('interrupts-extended'):
            raise _err('interrupts-extended is not supported by the partial '
                       'importer', node.path)
        raw = node.prop('interrupts')
        if raw is None:
            return [], ip
        if ip is None:
            raise _err('interrupts present without interrupt-parent',
                       node.path)
        ctl = phandles.get(ip)
        if ctl is None:
            raise _err(f'interrupt-parent phandle {ip} is unresolved',
                       node.path)
        if not self._effective_built(ctl):
            self.warn('DTS-IRQ-CONTROLLER-DISABLED', node.path,
                      f'{node.path}: interrupt controller {ctl.path} is '
                      'disabled or under a disabled ancestor; interrupts '
                      'skipped')
            return [], ip
        compat = _strings_prop(ctl, 'compatible')
        ncell = ctl.prop_u32('#interrupt-cells')
        if ncell is None or not _is_gic(compat) or ncell != 3:
            raise _err(f'interrupt controller {ctl.path} '
                       f'({list(compat)}, #interrupt-cells={ncell}) is not '
                       'a supported GIC 3-cell controller', node.path)
        if len(raw) % (4 * ncell):
            raise _err(f'interrupts length {len(raw)} is not {ncell} cells '
                       'per entry', node.path)
        ctl_id = controllers.get(ctl.path)
        if ctl_id is None:
            ctl_id = self._id_for(ctl)
            controllers[ctl.path] = ctl_id
        out = []
        for i in range(0, len(raw), 4 * ncell):
            typ, num, flags = struct.unpack('>3I', raw[i:i + 12])
            if typ == 0:  # SPI
                kind, irq_id, mask, line = 'spi', 32 + num, None, num
            elif typ == 1:  # PPI
                mask = (flags >> 8) & 0xff
                kind, irq_id = 'ppi', 16 + num
                line = _GIC_PPI_LINE_BASE + num
            else:
                raise _err(f'interrupts type {typ} unsupported (GIC SPI=0, '
                           'PPI=1 only)', node.path)
            dec = DecodedInterrupt(kind, num, irq_id, flags, mask,
                                   ctl_id, line)
            out.append(dec)
            self._ctl_lines[ctl_id] = max(self._ctl_lines.get(ctl_id, 0),
                                          line + 1,
                                          )
        return out, ip

    def _dts_prop_scalar(self, node: FdtNode, expr: str) -> Any:
        """Evaluate an alias ``dts:`` property expression.

        Explicit ``u32:``, ``str:`` and ``bool:`` prefixes select the
        type unambiguously; a bare ``<prop>`` uses the DT shape with a
        single NUL-terminated string checked before the 4-byte cell so a
        three-character string such as ``"smc"`` is a ``str``, not a u32.
        """
        kind = None
        if expr.startswith('u32:'):
            kind, name = 'u32', expr[4:]
        elif expr.startswith('str:'):
            kind, name = 'str', expr[4:]
        elif expr.startswith('bool:'):
            kind, name = 'bool', expr[5:]
        else:
            name = expr
        raw = node.prop(name)
        if raw is None:
            raise _err(f'missing property {name!r} required by the alias '
                       'table', node.path)
        if kind == 'u32':
            if len(raw) != 4:
                raise _err(f'property {name!r} is not one u32 cell',
                           node.path)
            return struct.unpack('>I', raw)[0]
        if kind == 'str':
            val = node.prop_string(name)
            return val
        if kind == 'bool':
            if len(raw) != 0:
                raise _err(f'property {name!r} is not an empty boolean',
                           node.path)
            return True
        if len(raw) == 0:
            return True
        if raw.endswith(b'\x00') and raw.count(b'\x00') == 1 and \
                all(0x20 <= b <= 0x7e for b in raw[:-1]):
            try:
                return raw[:-1].decode('ascii')
            except UnicodeDecodeError:
                pass
        if len(raw) == 4:
            return struct.unpack('>I', raw)[0]
        raise _err(f'property {name!r} has no scalar IR value (empty, '
                   'u32 or printable single string; use dts:u32:/'
                   'dts:str:/dts:bool:)', node.path)

    def _clock_ref_for(self, node: FdtNode, phandle: int,
                       cells: tuple[int, ...],
                       phandles: Mapping[int, FdtNode]
                       ) -> tuple[ClockRef | None, str | None]:
        cnode = phandles.get(phandle)
        if cnode is None:
            raise _err(f'clock phandle {phandle} is unresolved', node.path)
        if not self._effective_built(cnode):
            self.warn('DTS-CLOCK-DISABLED', node.path,
                      f'{node.path}: clock provider {cnode.path} is '
                      'disabled or under a disabled ancestor; clock '
                      'reference skipped')
            return None, None
        out_cells = cnode.prop_u32('#clock-cells')
        if out_cells is None:
            raise _err(f'clock provider {cnode.path} has no #clock-cells',
                       node.path)
        if out_cells > 1:
            raise _err(f'clock provider {cnode.path}: #clock-cells '
                       f'{out_cells} is unsupported (0 or 1)', node.path)
        if len(cells) != out_cells:
            raise _err(f'clock provider {cnode.path} takes {out_cells} '
                       f'arg cell(s), got {len(cells)}', node.path)
        index = cells[0] if cells else 0
        compat = _strings_prop(cnode, 'compatible')
        if 'fixed-clock' in compat:
            freq = cnode.prop_u32('clock-frequency')
            if freq is None:
                raise _err(f'fixed-clock {cnode.path} has no '
                           'clock-frequency', node.path)
            cid = self._fixed_clock_ids.get(cnode.path)
            if cid is None:
                cid = self._id_for_clock(cnode)
                self.clocks.append(ClockNode(
                    cid, 'source', hz=freq,
                    provenance=self.prov_at(cnode.path)))
                self._fixed_clock_ids[cnode.path] = cid
            return ClockRef(clock=cid), None
        target_id = self.node_map.get(cnode.path)
        if target_id is None:
            if not _strings_prop(cnode, 'compatible'):
                self.warn('DTS-CLOCK-UNRESOLVED', cnode.path,
                          f'clock provider {cnode.path} is not an imported '
                          'device; clock reference is not wired')
                return None, None
            target_id = self._id_for(cnode)
        names = _strings_prop(cnode, 'clock-output-names')
        output = names[index] if index < len(names) else f'clk{index}'
        return ClockRef(device=target_id, output=output), output

    def _id_for_clock(self, node: FdtNode) -> str:
        return self._id_for(node)

    def _parse_clocks(self, node: FdtNode,
                      phandles: Mapping[int, FdtNode]
                      ) -> list[tuple[str, ClockRef | None]]:
        raw = node.prop('clocks')
        if raw is None:
            return []
        if len(raw) % 4:
            raise _err(f'clocks length {len(raw)} is not a cell multiple',
                       node.path)
        names = _strings_prop(node, 'clock-names')
        cells = struct.unpack(f'>{len(raw) // 4}I', raw)
        out: list[tuple[str, ClockRef | None]] = []
        i = 0
        idx = 0
        while i < len(cells):
            ph = cells[i]
            i += 1
            cnode = phandles.get(ph)
            if cnode is None:
                raise _err(f'clock phandle {ph} is unresolved', node.path)
            name = names[idx] if idx < len(names) else f'clk{idx}'
            nout = cnode.prop_u32('#clock-cells')
            if nout is None:
                raise _err(f'clock provider {cnode.path} has no '
                           '#clock-cells', node.path)
            if nout > 1 or i + nout > len(cells):
                raise _err(f'clock provider {cnode.path}: cannot take '
                           f'{nout} cell(s) from clocks', node.path)
            args = tuple(cells[i:i + nout])
            i += nout
            if not self._effective_built(cnode):
                self.warn('DTS-CLOCK-DISABLED', node.path,
                          f'{node.path}: clock provider {cnode.path} is '
                          'disabled or under a disabled ancestor; clock '
                          'reference skipped')
                out.append((name, None))
                idx += 1
                continue
            ref, _out = self._clock_ref_for(node, ph, args, phandles)
            out.append((name, ref))
            idx += 1
        if names and len(names) != idx:
            raise _err(f'clock-names has {len(names)} name(s), clocks has '
                       f'{idx} reference(s)', node.path)
        return out

    # Alias mapper application

    def _apply_alias(self, node: FdtNode, dev: DeviceNode,
                     phandles: Mapping[int, FdtNode],
                     controllers: dict[str, str],
                     interrupts: tuple[DecodedInterrupt, ...],
                     raw_clocks: list[tuple[str, ClockRef | None]]
                     ) -> DeviceNode:
        hits = list(dict.fromkeys(c for c in dev.compatible
                                  if c in self.aliases))
        if len(hits) > 1:
            raise AliasLookupError(
                f'devices.{dev.id}: compatibles {hits} match several alias '
                'entries (ambiguous)', at=f'devices.{dev.id}')
        if not hits:
            return dev
        e = self.aliases[hits[0]]
        props = dict(dev.props)
        for pname, expr in e.props.items():
            if expr.source is not None:
                src = expr.source
                if not src.startswith(_DTS_PROP_PREFIX):
                    raise _err(f'alias {e.compatible!r}: prop {pname} '
                               f'source {src!r} is not dts:<prop>',
                               node.path)
                val = self._dts_prop_scalar(node, src[len(_DTS_PROP_PREFIX):])
                props[pname] = val
            elif pname not in props and expr.value is not None:
                props[pname] = expr.value
        # MMIO mappers
        mmio = list(dev.mmio)
        used_regions = {m.region for m in mmio}
        if e.mmio and not node.has_prop('reg'):
            raise _err(f'alias {e.compatible!r}: node has no reg for its '
                       'MMIO mapper', node.path)
        regs = self._decode_reg(node, _parent_of(self.tree, node),
                                dev.id) if e.mmio else []
        for m in e.mmio:
            base = self._reg_from(node, regs, m.base_from, 'base', dev.id)
            size = None if m.size_from is None else \
                self._reg_from(node, regs, m.size_from, 'size', dev.id)
            if m.region in used_regions:
                raise DtsCompileError(
                    f'devices.{dev.id}: alias maps MMIO region '
                    f'{m.region} twice', at=node.path)
            used_regions.add(m.region)
            mmio.append(MMIOMapping(
                m.region, base, size, m.priority, m.container,
                self.prov_at(node.path)))
        # IRQ mappers
        new_links = []
        irq_out = list(dev.irq_out)
        seen_lines = {o.line for o in irq_out}
        for m in e.irq:
            if node.has_prop('interrupts') and not interrupts:
                # disabled controller: already warned, skip the link
                continue
            dec = self._irq_from(node, interrupts, m, dev.id)
            if m.controller is not None and m.controller != dec.controller:
                raise ImportMismatchError(
                    f'devices.{dev.id}: alias expects controller '
                    f'{m.controller!r}, DTS interrupt-parent is '
                    f'{dec.controller!r}', at=node.path)
            if m.output not in seen_lines:
                oname = _sanitize(f'irq{m.output}')
                if any(o.name == oname for o in irq_out):
                    oname = _sanitize(f'irq_{len(irq_out)}')
                irq_out.append(IRQOutput(oname, m.output))
                seen_lines.add(m.output)
            lid = f'{dev.id}.irq{m.output}'
            if any(l.id == lid for l in self.irq_links + new_links):
                raise DtsCompileError(
                    f'devices.{dev.id}: duplicate IRQ link id {lid!r}',
                    at=node.path)
            new_links.append(IRQLink(
                lid, IRQRef(dev.id, m.output),
                IRQRef(dec.controller, dec.line),
                self.prov_at(node.path)))
        self.irq_links.extend(new_links)
        # Clock mappers
        clock_in = dict(dev.clock_in)
        names = _strings_prop(node, 'clock-names')
        mappers = () if dev.role == 'cpu' else e.clocks
        for m in mappers:
            ref = self._clock_for_mapper(node, m, raw_clocks, names,
                                         dev.id)
            if ref is not None:
                if m.period_mul != 1 or m.period_div != 1:
                    if ref.clock is None:
                        raise _err(f'devices.{dev.id}: clock {m.input!r} '
                                   'needs period_mul/div but its source is '
                                   'a device output, not a ClockNode',
                                   node.path)
                    did = self.ids.alloc(f'{dev.id}.{m.input}')
                    self.clocks.append(ClockNode(
                        did, 'derived', source=ref.clock,
                        period_mul=m.period_mul, period_div=m.period_div,
                        provenance=self.prov_at(node.path)))
                    ref = ClockRef(clock=did)
                clock_in[m.input] = ref
        return dataclasses.replace(
            dev, impl=e.impl,
            qom_type=dev.qom_type if dev.qom_type is not None
            else e.qom_type,
            python=dev.python if dev.python is not None else e.python,
            props=props, mmio=tuple(mmio), clock_in=clock_in,
            irq_out=tuple(irq_out), hooks=dev.hooks + e.hooks)

    def _reg_from(self, node: FdtNode, regs: list[RegRegion], expr: str,
                  what: str, dev_id: str) -> int:
        if expr not in ('dts:reg',) and not expr.startswith('dts:reg['):
            raise _err(f'devices.{dev_id}: MMIOMapper {what}_from '
                       f'{expr!r} is not supported (use dts:reg or '
                       'dts:reg[N])', node.path)
        idx = 0
        if expr.startswith('dts:reg['):
            try:
                idx = int(expr[len('dts:reg['):-1])
            except ValueError:
                raise _err(f'devices.{dev_id}: bad reg index in {expr!r}',
                           node.path) from None
        if idx < 0 or idx >= len(regs):
            raise _err(f'devices.{dev_id}: reg entry {idx} does not exist',
                       node.path)
        r = regs[idx]
        return r.base if what == 'base' else r.size

    def _irq_from(self, node: FdtNode, decs: tuple[DecodedInterrupt, ...],
                  m: IRQMapper, dev_id: str) -> DecodedInterrupt:
        expr = m.target_line_from or 'dts:interrupts'
        idx = 0
        if expr not in ('dts:interrupts',) and \
                not expr.startswith('dts:interrupts['):
            raise _err(f'devices.{dev_id}: IRQMapper target_line_from '
                       f'{expr!r} is not supported', node.path)
        if expr.startswith('dts:interrupts['):
            try:
                idx = int(expr[len('dts:interrupts['):-1])
            except ValueError:
                raise _err(f'devices.{dev_id}: bad interrupts index in '
                           f'{expr!r}', node.path) from None
        if idx < 0 or idx >= len(decs):
            raise _err(f'devices.{dev_id}: interrupt {idx} does not exist',
                       node.path)
        if m.cells is not None and m.cells not in (
                'gic', 'gic-v2', 'arm-gic', 'arm,gic-400',
                'arm,cortex-a7-gic', 'arm,cortex-a15-gic'):
            raise _err(f'devices.{dev_id}: IRQMapper cells decoder '
                       f'{m.cells!r} is not supported', node.path)
        return decs[idx]

    def _clock_for_mapper(self, node: FdtNode, m: ClockMapper,
                          raw_clocks: list[tuple[str, ClockRef | None]],
                          names: tuple[str, ...],
                          dev_id: str) -> ClockRef | None:
        if m.source_from not in ('dts:clocks',) and \
                not m.source_from.startswith('dts:clocks['):
            raise _err(f'devices.{dev_id}: ClockMapper source_from '
                       f'{m.source_from!r} is not supported', node.path)
        if m.name_from not in (None, 'dts:clock-names'):
            raise _err(f'devices.{dev_id}: ClockMapper name_from '
                       f'{m.name_from!r} is not supported', node.path)
        if m.source_from.startswith('dts:clocks['):
            try:
                idx = int(m.source_from[len('dts:clocks['):-1])
            except ValueError:
                raise _err(f'devices.{dev_id}: bad clocks index in '
                           f'{m.source_from!r}', node.path) from None
            if idx < 0 or idx >= len(raw_clocks):
                raise _err(f'devices.{dev_id}: clock {idx} does not exist',
                           node.path)
            return raw_clocks[idx][1]
        if m.name_from == 'dts:clock-names':
            if m.input in names:
                idx = names.index(m.input)
                if idx >= len(raw_clocks):
                    raise _err(f'devices.{dev_id}: clock name {m.input!r} '
                               'has no clocks entry', node.path)
                return raw_clocks[idx][1]
            if len(raw_clocks) == 1:
                return raw_clocks[0][1]
            if not names and not raw_clocks:
                return None
            # fall back to a clock input keyed by input
            for name, ref in raw_clocks:
                if name == m.input:
                    return ref
            raise _err(f'devices.{dev_id}: clock input {m.input!r} is not '
                       f'in clock-names {list(names)}', node.path)
        if raw_clocks:
            return raw_clocks[0][1]
        return None

    def run(self) -> DtsImport:
        root = self.tree.root
        # phandle map
        phandles: dict[int, FdtNode] = {}
        for n in self.tree.nodes.values():
            if n.phandle is not None:
                phandles[n.phandle] = n
        controllers: dict[str, str] = {}
        # /memreserve/ entries: higher-priority RAM overlays, like
        # reserved-memory children.
        for i, (addr, size) in enumerate(self.tree.memreserve):
            if size == 0:
                continue
            at = f'/memreserve/{i}'
            if not self._is_aligned(addr):
                self.warn('DTS-RESERVED-UNALIGNED', at,
                          f'{at}: base {addr:#x} is not {_REGION_ALIGN}'
                          '-byte aligned; skipped')
                continue
            ident = self.ids.alloc(f'memreserve_{i}')
            self.node_map[at] = ident
            self.memory.append(MemoryNode(
                ident, 'ram', addr, size, priority=1,
                provenance=self.prov_at('/')))
            self.regs[ident] = (RegRegion(addr, size),)
        # traversal carries inherited interrupt-parent
        self._visit(root, None, phandles, controllers, depth=0)
        # finalize controllers
        for cpath, cid in controllers.items():
            num = max(32, self._ctl_lines.get(cid, 0))
            self.controllers.append(InterruptController(
                cid, cid, num, (),
                self.prov_at(cpath)))
        boot = self._make_boot(controllers)
        sources = []
        for r in self.dtb.inputs:
            if r.entry.kind not in ('dts', 'overlay'):
                raise _err(f'DtbArtifact input {r.entry.id} has kind '
                           f'{r.entry.kind}', '<dtb>')
            sources.append(SourceRef(r.entry.id, r.entry.kind))
        machine = MachineIR(
            name=self.name, target=self.target,
            compatible=_strings_prop(root, 'compatible'),
            description=root.prop_string('model'),
            sources=tuple(sources),
            memory=tuple(self.memory),
            clocks=tuple(self.clocks),
            controllers=tuple(self.controllers),
            devices=tuple(self.devices),
            irq_links=tuple(self.irq_links),
            boot=boot,
        )
        return DtsImport(
            machine, self.dtb, FrozenMap(self.node_map), tuple(self.diags),
            FrozenMap({k: tuple(v) for k, v in self.regs.items()}),
            FrozenMap({k: tuple(v)
                       for k, v in self.interrupts.items()}))

    def _is_simple_bus(self, node: FdtNode) -> bool:
        return 'simple-bus' in _strings_prop(node, 'compatible')

    def _visit(self, node: FdtNode, parent_phandle: int | None,
               phandles: Mapping[int, FdtNode],
               controllers: dict[str, str], *, depth: int = 0) -> None:
        if depth > MAX_FDT_DEPTH:
            raise _err(f'node depth exceeds the {MAX_FDT_DEPTH}-level cap',
                       node.path)
        if node.path == '/':
            self._visit_root_children(node, phandles, controllers, depth)
            return
        if node.path == '/memory' or node.path.startswith('/memory@') or \
                node.prop_string('device_type') == 'memory':
            self._add_memory(node, _parent_of(self.tree, node))
            return
        if node.path == '/reserved-memory':
            if not self._built(node):
                return
            self._add_reserved(node)
            return
        if node.path == '/cpus':
            if not self._built(node):
                return
            for c in node.children:
                self._visit_cpu(c, phandles, controllers)
            return
        if node.path in ('/chosen', '/secure-chosen', '/aliases', '/psci',
                         '/__symbols__', '/__fixups__', '/__local_fixups__'):
            return
        if not self._built(node):
            return
        my_ip = node.prop_u32('interrupt-parent')
        if my_ip is None:
            my_ip = parent_phandle
        if self._is_simple_bus(node):
            for c in node.children:
                self._visit(c, my_ip, phandles, controllers, depth=depth + 1)
            return
        compat = _strings_prop(node, 'compatible')
        if not compat:
            # container or ignored node; recurse to its children
            for c in node.children:
                self._visit(c, my_ip, phandles, controllers, depth=depth + 1)
            if node.has_prop('reg'):
                self.warn('DTS-NODE-NO-COMPATIBLE', node.path,
                          f'{node.path}: node has reg but no compatible; '
                          'left for L3/overrides')
            return
        # fixed-clock node -> ClockNode only
        if 'fixed-clock' in compat:
            cid = self._fixed_clock_ids.get(node.path)
            if cid is None:
                cid = self._id_for(node)
                freq = node.prop_u32('clock-frequency')
                if freq is None:
                    raise _err('fixed-clock has no clock-frequency',
                               node.path)
                self.clocks.append(ClockNode(
                    cid, 'source', hz=freq,
                    provenance=self.prov_at(node.path)))
                self._fixed_clock_ids[node.path] = cid
            return
        ident = self._id_for(node)
        if node.has_prop('interrupt-controller') or _is_gic(compat):
            controllers.setdefault(node.path, ident)
        prov = self.prov_at(node.path)
        parent = _parent_of(self.tree, node)
        regs = self._decode_reg(node, parent, ident,
                                allow_address_only=True) \
            if node.has_prop('reg') else []
        if regs:
            self.regs[ident] = tuple(regs)
        elif node.has_prop('reg'):
            self.warn('DTS-REG-ADDRESS-ONLY', node.path,
                      f'{node.path}: reg has no size (#size-cells = 0); '
                      'bus address is not represented in the partial IR')
        decs, _ip = self._decode_interrupts(node, my_ip, phandles,
                                            controllers)
        if decs:
            self.interrupts[ident] = tuple(decs)
        is_cpu = node.prop_string('device_type') == 'cpu'
        if is_cpu:
            if node.has_prop('clocks'):
                self.warn('DTS-CPU-CLOCK', node.path,
                          f'{node.path}: CPU clocks are not representable '
                          'as clock_in (a CPU takes no clock in the IR); '
                          'ignored')
            raw_clocks: list[tuple[str, ClockRef | None]] = []
            clock_in: dict[str, ClockRef] = {}
        else:
            raw_clocks = self._parse_clocks(node, phandles)
            clock_in = {name: ref for name, ref in raw_clocks
                        if ref is not None}
        dev = DeviceNode(
            ident, 'cpu' if is_cpu else 'device',
            tuple(compat), None, None, {}, None, None, (), None, None,
            clock_in, {}, {}, (), (), (), True, prov)
        dev = self._apply_alias(node, dev, phandles, controllers, decs,
                                raw_clocks)
        self.devices.append(dev)
        # children (a device may also have children; traverse as devices)
        for c in node.children:
            self._visit(c, _ip, phandles, controllers, depth=depth + 1)

    def _visit_root_children(self, root: FdtNode,
                             phandles: Mapping[int, FdtNode],
                             controllers: dict[str, str],
                             depth: int) -> None:
        # root properties interrupt-parent inherited
        ip = root.prop_u32('interrupt-parent')
        for c in root.children:
            if c.name in ('cpus', 'reserved-memory', 'chosen',
                          'secure-chosen', 'aliases', 'psci',
                          '__symbols__', '__fixups__', '__local_fixups__',
                          'clocks'):
                self._visit(c, ip, phandles, controllers, depth=depth + 1)
                continue
            if c.name == 'memory' or c.name.startswith('memory@') or \
                    c.prop_string('device_type') == 'memory':
                self._add_memory(c, root)
                continue
            self._visit(c, ip, phandles, controllers, depth=depth + 1)

    def _visit_cpu(self, node: FdtNode,
                   phandles: Mapping[int, FdtNode],
                   controllers: dict[str, str]) -> None:
        if node.prop_string('device_type') != 'cpu' and \
                not node.name.startswith('cpu@'):
            if node.name not in ('cpu-map', 'idle-states'):
                self.warn('DTS-CPUS-IGNORED', node.path,
                          f'{node.path}: not a CPU node; ignored')
            return
        if not self._built(node):
            return
        ident = self._id_for(node)
        prov = self.prov_at(node.path)
        if node.has_prop('reg'):
            self.warn('DTS-CPU-REG', node.path,
                      f'{node.path}: CPU reg/hardware id is not represented '
                      'in the IR (partial)')
        if node.has_prop('clocks'):
            self.warn('DTS-CPU-CLOCK', node.path,
                      f'{node.path}: CPU clocks are not representable as '
                      'clock_in (a CPU takes no clock in the IR); ignored')
        compat = tuple(_strings_prop(node, 'compatible'))
        dev = DeviceNode(ident, 'cpu', compat, None, None, {}, None, None,
                         (), None, None, {}, {}, {}, (), (), (), True, prov)
        dev = self._apply_alias(node, dev, phandles, controllers, (), [])
        self.devices.append(dev)

    def _add_memory(self, node: FdtNode, parent: FdtNode) -> None:
        if not self._built(node):
            return
        regs = self._decode_reg(node, parent, node.name)
        if not regs:
            raise _err('memory node has no reg property', node.path)
        for r in regs:
            if not self._is_aligned(r.base):
                raise _err(f'memory region {r.base:#x}+{r.size:#x}: base '
                           f'is not {_REGION_ALIGN}-byte aligned', node.path)
        base_id = self._id_for(node)
        for i, r in enumerate(regs):
            ident = base_id if i == 0 else self.ids.alloc(f'{base_id}_{i}')
            prov = self.prov_at(node.path)
            self.memory.append(MemoryNode(
                ident, 'ram', r.base, r.size, provenance=prov))
            self.regs[ident] = self.regs.get(ident, ()) + \
                (RegRegion(r.base, r.size),)

    def _add_reserved(self, rnode: FdtNode) -> None:
        rparent = rnode
        for c in rnode.children:
            if not self._built(c):
                continue
            if not c.has_prop('reg'):
                self.warn('DTS-RESERVED-NO-REG', c.path,
                          f'{c.path}: reserved-memory child has no reg; '
                          'skipped')
                continue
            regs = self._decode_reg(c, rparent, c.name)
            if not all(self._is_aligned(r.base) for r in regs):
                self.warn('DTS-RESERVED-UNALIGNED', c.path,
                          f'{c.path}: reserved region base is not '
                          f'{_REGION_ALIGN}-byte aligned; skipped')
                continue
            if 'no-map' in c.properties:
                self.warn('DTS-RESERVED-NOMAP', c.path,
                          f'{c.path}: no-map is not representable in the '
                          'IR; mapped as a higher-priority RAM overlay')
            base_id = self._id_for(c)
            for i, r in enumerate(regs):
                ident = base_id if i == 0 else \
                    self.ids.alloc(f'{base_id}_{i}')
                self.memory.append(MemoryNode(
                    ident, 'ram', r.base, r.size, priority=1,
                    provenance=self.prov_at(c.path)))
                self.regs[ident] = self.regs.get(ident, ()) + \
                    (RegRegion(r.base, r.size),)

    def _make_boot(self, controllers: Mapping[str, FdtNode]
                   ) -> BootSpec | None:
        del controllers
        chosen = self.tree.root.child('chosen')
        if chosen is None:
            return None
        if not self._built(chosen):
            return None
        bootargs = chosen.prop_string('bootargs')
        if chosen.has_prop('linux,initrd-start') or \
                chosen.has_prop('linux,initrd-end'):
            self.warn('DTS-CHOSEN-INITRD', chosen.path,
                      f'{chosen.path}: initrd address properties are not '
                      'host paths; pass boot_initrd to import_dtb')
        kernel = self.boot_kernel
        if kernel is None:
            self.warn('DTS-BOOT-KERNEL-MISSING', chosen.path,
                      f'{chosen.path}: DT carries no host kernel path; '
                      'boot left unset for L3/overrides (pass boot_kernel '
                      'to build DirectBoot now)')
            return None
        cpu = self.entry_cpu
        if cpu is None:
            cpu = next((d.id for d in self.devices if d.role == 'cpu'), None)
            if cpu is None:
                self.warn('DTS-BOOT-NO-CPU', chosen.path,
                          f'{chosen.path}: no enabled CPU for entry_cpu')
                return None
        psci = None
        pnode = self.tree.root.child('psci')
        if pnode is not None and self._effective_built(pnode):
            method = pnode.prop_string('method')
            if method in ('smc', 'hvc', 'disabled'):
                psci = method
            elif method is not None:
                self.warn('DTS-PSCI-METHOD', pnode.path,
                          f'{pnode.path}: unsupported PSCI method '
                          f'{method!r}; psci_conduit left unset')
        return BootSpec(
            'direct', cpu, (),
            DirectBoot(kernel, self.boot_initrd,
                       SourceRef(self.base_source, 'dts'),
                       bootargs, False, psci),
            self.prov_at(chosen.path))


def import_dtb(dtb: DtbArtifact, aliases: Any = None, *,
               name: str | None = None, target: str = 'arm',
               boot_kernel: str | None = None,
               boot_initrd: str | None = None,
               entry_cpu: str | None = None) -> DtsImport:
    """
    Import a cached compiled DTB into a partial `MachineIR`.

    ``dtb`` is the `DtbArtifact` of
    `pyqemu.catalogue.InputCache.compile_dtb`; its verified bytes and
    base-DTS provenance are used, the source DTS is never re-read.
    ``aliases`` is None, a mapping or an iterable of `AliasEntry`.
    ``name``/``target`` fill the required `MachineIR` fields (defaults:
    root ``model`` or the catalogue id, target ``"arm"``).
    ``boot_kernel``/``boot_initrd``/``entry_cpu`` supply the host direct
    boot paths the DT itself does not carry.
    """
    return _Importer(dtb, aliases, name=name, target=target,
                     boot_kernel=boot_kernel, boot_initrd=boot_initrd,
                     entry_cpu=entry_cpu).run()
