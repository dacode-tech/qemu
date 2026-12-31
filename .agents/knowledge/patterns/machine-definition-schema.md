# Machine-definition schema and override precedence

Store: `qemu:U21` · Epic: E5 · Decisions: D3 (gating), D18 (+ OC6-B
exception), D22, D20/D25, D8/D11/D17/D23, D1, D4, D5/D6 interface, D9,
D24 amendment · Status: design note reviewed 2026-12-19; OC1-OC11
resolved in section 5; no code.

**Validated** bullets cite a source line or a signed decision in
[`.agents/decisions.md`](../../decisions.md). **Recommended** bullets are
this note's proposal for U22-U25; the choices resolved by the user on
2026-12-19 are recorded in section 5. No production or importable code is
in this note; the snippets are declarative illustrations of the schema.

## When to Use

Before `qemu:U22` (SVD parsing and register-map generation), `qemu:U23`
(L3 overrides), `qemu:U24` (construct the 1P SoC from IR and compare with
the C board), `qemu:U25` (fixtures), or any change to the normalized
machine IR, alias table, SVD import mapping or precedence rules. D3 makes
this schema the gate for U22; D18 makes the normalized Python machine IR
the contract; D22 pins the DTS/SVD inputs.

The two worked examples are in section 6: the STM32F405/Netduino Plus 2
board using the existing C board as the oracle, and a minimal board with
a Python peripheral, a construction-time hook and an SVD-backed stub.

See also [`stm32mp1-bringup.md`](stm32mp1-bringup.md) for the STM32MP1
bring-up analysis that extends this schema with views, link-valued
properties, CPU-sourced IRQs, the boot section, shared memory and the
DTS importer. It leaves the choices in this note unchanged.

## 1. Scope, layers and the contract

### 1.1 Layers and owners

The layers are the adoption-plan layers
([`pyqemu-adoption-plan.md`](pyqemu-adoption-plan.md) lines 208-263).
The normalized Python machine IR is the single contract every layer
imports into or consumes; DTS and SVD are importers, not alternatives
to the IR (D18, `.agents/decisions.md:318-329`).

| Layer | Owner | Inputs | Output | Runs where |
|---|---|---|---|---|
| L1 DTS importer | E5 / 1P | pinned DTS sources/includes + overlays, user flags/includes/defines, `cpp`, `dtc -@` DTB (cached, section 3.4) | partial `MachineIR` topology (D19), diagnostics | pure Python, no QEMU |
| L2 SVD importer | E5 / U22 | pinned SVD files (D22) | `RegisterBlock`s + peripheral address/IRQ cross-check | pure Python, no QEMU |
| L3 Python machine/components | U21-U24 | IR + alias table + user overrides | a constructed machine inside one QEMU process | inside the M1 construction hook |
| L4 composition | E7/E8 | component specs, ports, links, process placement | a running multi-process simulation | coordinator; never imports QEMU |

The IR/DTS/SVD layers are construction-time only. They establish the
low-level QEMU objects; once built, runtime execution is C. The only
runtime Python is a Python peripheral (E6/D4), per-register/field hooks
on C/`svd_stub` blocks (OC6-B, an explicit D18 exception), and
connector/medium communication (E8). This is D18's performance boundary
(`.agents/decisions.md:321-326`; `pyqemu-adoption-plan.md:219-223`).

Ownership rules (from `pyqemu-adoption-plan.md:225-240`):

- L1/L2 data is never hand-edited inside QEMU. Overrides live in L3
  machine files versioned with the board definition (the D10 rule for
  generated artefacts).
- L3 consumes the IR; it does not parse DTS or SVD. DTS and SVD are
  optional per SoC, so a hand-written Python IR is legal.
- Alias table: data mapping a `compatible` string to a construction
  choice (`qom`, `python`, `svd_stub`, `unimp`) plus property, register,
  MMIO, IRQ, clock and bus mappers. Small named Python mapper hooks are
  allowed for binding-specific cell decoding; they run at construction
  time only.
- The IR is immutable input to construction. No runtime object reaches
  back into the IR.

### 1.2 What U22-U24 and U16 consume

| Unit | Consumes | Delivers |
|---|---|---|
| U22 | `RegisterBlock`/`Register`/`Field` schema, SVD mapping, catalogue shape, diagnostics | SVD parser, register-map generation, cross-check report, pinned hashes (D22) |
| U23 | `Override`, `AliasEntry`, `Hook`, `PythonImpl`, `MachineIR` | L3 machine file, alias table application, override resolution and merge report |
| U24 | complete `MachineIR` through `build(m)` | 1P SoC machine built from IR, compared with the C board (`qemu:U24`) |
| U25 | schema examples, validation errors, SVD dialect fixtures | fixtures for dialect gaps, mismatches, warnings and overrides |
| U16 hook | `build(m)` inside the M1 hook (`pyqemu/qemu/pyqemu-board.c:49-71`; [`high-level-api.md`](high-level-api.md) lines 293-373) | the machine construction surface and BQL/phase context |

Construction sequence (recommended; no code in this note):

1. Load pinned inputs through the catalogue, verify hashes (D22);
   resolve/compile DTS to a DTB and reuse or rebuild the caches
   (OC4, sections 3.3 and 3.4).
2. Import DTS and SVD into partial IR and cross-check
   (section 3).
3. Resolve aliases and validate the IR (section 2).
4. Apply L3 overrides in declared order and produce the merge report
   (section 4).
5. Validate the final construction plan before QEMU is touched (R8).
6. Inside `build(m)` of the M1 hook, call the high-level API:
   `m.add_cpu`, `m.add_ram`, `m.clock`, `Device`, `m.attach`,
   `m.add_peripheral`, `dev.mmio[n].map`, `dev.irq_out[n].connect`,
   `dev.clock_in(name).connect`, `m.sysbus` (as listed in
   `high-level-api.md:45-206` and `pyqemu-adoption-plan.md:212-217`).
7. Runtime is C, except Python peripherals and connectors (D18).

The L3 Python machine file is the composition point (illustrative, not
importable code): it holds the board definition, invokes the DTS/SVD
importers with the alias table and override tuple, and exposes the
`build(m)` function consumed by U16's M1 hook:

```python
# boards/netduinoplus2.py (L3 machine file, illustrative)
ALIASES = STM32F405_ALIASES
OVERRIDES = (  # the Python override layer; applied before validation
    Override("i2c1.CR1", "merge", {"reset": 0x0000}, "board errata", ...),
)
IR = compose_ir(
    dts=import_dts("stm32f405-zephyr-dtsi", "netduinoplus2-board-dts"),
    svd=import_svd("stm32f405-svd"),
    aliases=ALIASES,
    overrides=OVERRIDES,
)

def build(m):                     # registered as the M1 construction hook
    construct_from_ir(m, IR, ALIASES)   # U23/U24 implementation
```

Process model (D1): IR, alias-table and catalogue data are pure Python
and can be validated in the coordinator before spawning; a child gets an
importable `module:function` and JSON-compatible arguments, never a
pickled closure (`high-level-api.md:357-361`; `binding-boundary.md:121-153`).
No mutable process-global table holds per-machine state; one machine per
process remains the QEMU limit (`include/hw/core/boards.h:27`,
`hw/core/machine.c:238`; D1 `.agents/decisions.md:128-143`). Per-instance
state lives in QOM objects or Python peripheral instances; any cache or
warning counter added later must be owned by the construction or the
machine, not a module global.

### 1.3 D3 and D18 wording

D3 signed "SVD-first register maps plus a declarative machine schema
with Python overrides and escape hatches", with SVD as a preprocessing
source for register maps, default values and POR/reset values and
registers not covered by the device model warning rather than faulting
(D3 `.agents/decisions.md:27-40`). D18 signed A2: the normalized Python
machine IR is the contract, DTS and SVD are importers into it, and the
construction layers are construction-time only
(`.agents/decisions.md:318-329`). This note implements both: the IR is
the declarative schema; SVD is a preprocessing importer into register
blocks; Python overrides and escape hatches live in L3; runtime stays C
except E6/E8.

## 2. Normalized IR schema

The IR is a tree of frozen Python dataclasses (pure Python, no QEMU
import). Names are ASCII identifiers with `_.-` where they become QOM
names or paths; addresses and sizes are unsigned 64-bit byte values;
register widths are bits; clock frequencies are Hz. A field is
**required** unless marked optional with an explicit default; no
guest-visible value is silently zero-filled.

### 2.1 Top-level value

Illustrative declarations (not importable code):

```python
@dataclass(frozen=True)
class Provenance:
    source: Literal["ir", "dts", "svd", "firmware", "alias", "override",
                    "unimp"]
    source_id: str                 # catalog id, alias key or machine file
    location: str                  # DTS path/label, SVD XML path, archive
                                   # member path or override locator
    catalog_sha256: str | None = None  # required for dts/svd/firmware
                                   # provenance; for firmware the pinned
                                   # archive member's sha256 (U399)

@dataclass(frozen=True)
class SourceRef:
    catalog_id: str
    kind: Literal["dts", "svd", "overlay"]

@dataclass(frozen=True)
class FirmwareImage:
    path: str                      # host path, validated before construction
    format: Literal["elf", "raw"]
    provenance: Provenance
    cpu: str | None = None         # keyword-only; optional CPU id
    load_address: int | None = None  # keyword-only; required for raw, not elf
    view: str | None = None        # keyword-only; view id (D68)
    offset: int = 0                # keyword-only; raw file offset (D68)
    load_address_offset: int = 0   # keyword-only; ELF address offset (D68)

@dataclass(frozen=True)
class DirectBoot:
    kernel: str
    initrd: str | None = None
    dtb: str | SourceRef | None = None
    cmdline: str | None = None
    secure_boot: bool = False
    psci_conduit: Literal["disabled", "smc", "hvc"] | None = None

@dataclass(frozen=True)
class BootSpec:
    mode: Literal["firmware", "direct"]
    entry_cpu: str | None = None
    images: tuple[FirmwareImage, ...] = ()
    direct: DirectBoot | None = None
    provenance: Provenance | None = None

@dataclass(frozen=True)
class MachineIR:
    name: str                      # board/machine id, QOM-safe name
    target: str                    # QEMU target, e.g. "arm"
    compatible: tuple[str, ...] = ()
    description: str | None = None
    props: Mapping[str, int | bool | str] = field(default_factory=dict)
    sources: tuple[SourceRef, ...] = ()
    memory: tuple[MemoryNode, ...] = ()
    views: tuple[ViewNode, ...] = ()              # D65
    shared_memory: tuple[SharedRAM, ...] = ()     # D60/D70
    buses: tuple[BusNode, ...] = ()
    clocks: tuple[ClockNode, ...] = ()
    controllers: tuple[InterruptController, ...] = ()
    devices: tuple[DeviceNode, ...] = ()
    irq_links: tuple[IRQLink, ...] = ()
    firmware: tuple[FirmwareImage, ...] = ()
    boot: BootSpec | None = None                  # D69
    overrides: tuple[Override, ...] = ()
    hooks: tuple[Hook, ...] = ()
    ports: tuple[PortDecl, ...] = ()
    can_buses: tuple[CanBusNode, ...] = ()        # D77 O12
    netdevs: tuple[NetdevSpec, ...] = ()          # D92 Q7 (U492)
```

| Field | Type | Required | Rule |
|---|---|---|---|
| `name` | `str` | yes | `[A-Za-z0-9_.-]+`; unique within a definition |
| `target` | `str` | yes | matches the binding target (`pyqemu/board.py:221-224`) |
| `compatible` | `tuple[str, ...]` | no | exact match keys for the alias table |
| `props` | mapping scalar | no | only names in `WRITABLE_PROPS` (D27; `pyqemu/board.py:206-218`); unknown name `UnknownPropertyError`/`ValueError`; file-loading properties forbidden |
| `sources` | `tuple[SourceRef]` | no | every DTS/SVD input used; resolved through the catalogue |
| `memory`, `views`, `shared_memory`, `buses`, `clocks`, `controllers`, `devices`, `irq_links` | tuples | no | cross-references validated as below; the id namespaces of `memory`, `views`, `shared_memory` and `devices` are disjoint (`DuplicateNameError`) |
| `firmware` | `tuple[FirmwareImage]` | no | construction-time file load, never a D27 machine property |
| `netdevs` | `tuple[NetdevSpec]` | no | D92 Q7 (N3, `qemu:U492`): network backends lowered by `Machine.add_netdev` before the devices, in order; checked by `pyqemu.ir.netdev_problem` (below); a NIC names one by its `netdev` string prop |

`NetdevSpec(id, kind, options={}, slirp=False, provenance=None)`
(`pyqemu/ir.py`, D92 Q7, `qemu:U492`; the name `NetdevSpec` is D92
approved, `MachineIR.netdevs`, the `netdevs` override section and the
`NETDEV_*`/`netdev_problem`/`netdev_json` helpers were approved by
the D92 follow-up of 2026-12-31) is one QEMU netdev, lowered
through QMP `netdev_add`'s own path (`pyqemu_board_netdev_add()`):

- `id`: a QEMU id (a letter, then letters, digits, `-`, `.`, `_`);
  an overrides target `netdevs.<id>` (report kind `netdev`, merge keys
  `kind`, `options`, `slirp`).
- `kind`: one of `NETDEV_KINDS` = `tap`, `bridge`, `stream`, `dgram`,
  `socket`, `hubport`, `x-pyqemu-link` (E3; refused by QEMU in a build
  without `--enable-pyqemu-link`) and `user` (slirp). `user` needs
  `slirp=True` (D47/D93 explicit request); `slirp=True` with another
  kind is refused.
- `options`: the kind's QAPI `Netdev` members as QMP `netdev_add` takes
  them (`NETDEV_OPTIONS`, from `qapi/net.json`; required ones in
  `NETDEV_REQUIRED`: stream `addr`, hubport `hubid`, x-pyqemu-link
  `chardev`/`peer-id`/`auth`). The IR has no chardev spec: an
  x-pyqemu-link netdev's `chardev` must already exist when the IR is
  lowered (made by the hook before `construct_from_ir`, U494). Values
  are str (no NUL), int, bool or
  mappings/lists of them (`fd` is a str; `addr`/`local`/`remote` are
  SocketAddress mappings). Python checks names and value shapes only;
  QAPI checks the types.
- A NIC joins it by the qdev `netdev` string property (not a `LinkRef`:
  `DEFINE_NIC_PROPERTIES` is a `str`). The property is not
  cross-checked against `netdevs` (a caller may make a netdev in the
  hook first, as with chardevs); an unknown id fails in QEMU at
  construction (D26).
- A descriptor named in the options becomes QEMU's (as with `-netdev`).

| `boot` | `BootSpec \| None` | no | boot schema (D69): `mode` is `firmware` or `direct`; `direct` is required iff `mode == "direct"`, `entry_cpu` names an enabled CPU (required for `direct`), and `images` follow the firmware rules. Direct boot is lowered since U416 (`prepare(..., dtbs=...)` builds a `DirectBootPlan`, see below); firmware (non-direct) boot remains schema-only (D68, W5). D78 adds no `DirectBoot` schema fields; the DK2 direct-boot variant is `qemu:U417` |
| `overrides` | `tuple[Override]` | no | applied in tuple order; see section 4 |
| `hooks` | `tuple[Hook]` | no | construction-time only at machine level |
| `ports` | `tuple[PortDecl]` | no | opaque D6/E8 endpoint metadata (section 4.6) |

`FirmwareImage` fields: `path: str` (required, host path validated
before construction), `format: Literal["elf", "raw"]` (required),
`cpu: str | None` (optional CPU id), `load_address: int | None`
(required for `raw`, forbidden for `elf`), `provenance: Provenance`,
`view: str | None` (optional view id, D68), `offset: int` (raw file
offset, default 0, ELF requires 0) and `load_address_offset: int` (ELF
load-address offset, default 0, raw requires 0; D68). The W2 construct
layer accepts these fields and rejects non-default `view`/`offset`/
`load_address_offset` at build with `NotImplementedError` (the D68 C
loader is W5). Since D79 that stays: full-boot firmware loading is owned
by the high-level runtime script and the board/media APIs, and the IR
gets no `BootSpec(mode='firmware')`/`FirmwareImage` view lowering. The
D68 C loader landed as a high-level primitive instead (`qemu:U442`,
`Machine.load`/`View.load`, high-level-api.md "Firmware loading").

`DirectBoot` fields: `kernel: str` (non-empty host path), `initrd:
str | None`, `dtb: str | SourceRef | None`, `cmdline: str | None`,
`secure_boot: bool` (default False), `psci_conduit:
Literal["disabled", "smc", "hvc"] | None`. `BootSpec.images` are
validated like `MachineIR.firmware`.

Since U416 (D69), `prepare(..., dtbs=...)` builds a `DirectBootPlan`
(exported from `pyqemu.construct`) for a direct boot; the `dtbs` mapping
resolves a `SourceRef` direct `dtb` from catalogue id to compiled DTB.
Direct boot is implemented for arm targets only (`_DIRECT_TARGETS`) and
still requires a `dtb`. The kernel and initrd are loaded with
`Memory.write_rom` and reloaded on every system reset; the DTB is
patched in Python with `pyqemu.dts.fixup_boot_fdt` (`FdtEditor` /
`write_fdt`, stdlib only, v17 header) including a `/psci` node for
`smc`/`hvc`. Reset state sets r0 = 0, r1 = 0xffffffff, r2 = dtb and
PC = kernel. `secure_boot=False` on a CPU with EL3 enters non-secure
EL2 (if present) else EL1 through the `arm_emulate_firmware_reset`
target hook; `secure_boot=True` keeps EL3. `psci_conduit` sets the CPU
`psci-conduit` property and `start-powered-off` on secondary CPUs.
A direct boot on a CPU with memory/secure-memory view links is refused
until U417. `boot.images` beside a direct boot and `ir.firmware` with
`cpu=` beside a direct boot are refused; `ir.firmware` raw ranges are
overlap-checked with the direct-boot ranges, and `cmdline=''` leaves
the DT's bootargs. Firmware (non-direct) boot and firmware view loading
remain schema-only (D68).

D78 (2026-12-29, user, option 5 with defaults) adds no `DirectBoot`
schema fields and no declarative reset-time register list. The
high-level STM32MP157C-DK2 machine definition selects a direct-boot
mode/run profile and assembles an IR variant with DDR as plain RAM at
`0xC0000000` in system memory (no TZC firewall; the normal machine
keeps the TZC), the ETZPC/peripheral security pre-opened for
non-secure Linux as a hardcoded direct-boot profile (the ROM/secure-only
permanence stays), and RCC/clocks plus `RCC_BDCR`
(LSEON+RTCCKEN+RTCSRC=LSE, `0x00110021`) pre-configured in the machine
definition construction path. The generic loader picks the largest
system RAM, keeps `write_rom` loads reloaded on reset, patches the DTB,
sets reset registers/PC, applies the Arm firmware-reset EL drop and
sets the PSCI conduit + `/psci`. `qemu:U417` implements the variant,
profile and tests. QEMU's PSCI emulation covers the standard TF-A
services only; ST SIP SVC and OP-TEE services are not emulated, so
attempt a kernel boot first and add a direct-boot-only mock SMC handler
only for ST SIP calls actually observed.

### 2.2 Memory map, buses and devices

```python
@dataclass(frozen=True)
class ViewNode:
    id: str
    base: Literal["system"] | None   # "system" shows sysmem at base_priority
    base_priority: int = -1
    provenance: Provenance | None = None

@dataclass(frozen=True)
class SharedRAM:
    id: str
    size: int                        # > 0, multiple of 4096
    provenance: Provenance | None = None

@dataclass(frozen=True)
class LinkRef:
    view: str | None = None
    memory: str | None = None
    device: str | None = None        # exactly one set

@dataclass(frozen=True)
class MemoryNode:
    id: str
    kind: Literal["ram", "rom", "alias", "container"]
    base: int
    size: int
    priority: int = 0
    container: str | None = None    # container MemoryNode id; None = system memory
    owner: str | None = None        # must be None in v0 (machine-owned)
    alias_of: str | None = None     # required iff kind == "alias"
    alias_offset: int = 0
    read_only: bool = False         # implied true for rom/alias-of-rom
    provenance: Provenance | None = None

@dataclass(frozen=True)
class BusNode:
    id: str
    kind: str                       # "sysbus" or a QOM bus type name
    provider: str | None = None     # device id; None = system bus
    local_name: str | None = None   # dev.bus(local_name) on the provider
    provenance: Provenance | None = None

@dataclass(frozen=True)
class MMIOMapping:
    region: int                     # sysbus MMIO index; alias table or SVD assigns it
    base: int
    size: int | None = None         # expected region size for cross-check
    priority: int = 0
    container: str | None = None    # MemoryNode id; None = system memory
    provenance: Provenance | None = None

@dataclass(frozen=True)
class DeviceNode:
    id: str
    role: Literal["device", "cpu", "soc"] = "device"
    compatible: tuple[str, ...] = ()
    impl: Literal["qom", "python", "svd_stub", "unimp"] | None = None
    qom_type: str | None = None
    props: Mapping[str, int | bool | str] = field(default_factory=dict)
    bus: str | None = None          # BusNode id; None = system bus
    bus_address: int | None = None  # address on a non-MMIO bus (I2C/SPI)
    mmio: tuple[MMIOMapping, ...] = ()
    registers: RegisterBlock | None = None
    python: PythonImpl | None = None
    clock_in: Mapping[str, ClockRef] = field(default_factory=dict)
    clock_out: Mapping[str, str] = field(default_factory=dict)
    links: Mapping[str, LinkRef] = field(default_factory=dict)
    irq_out: tuple[IRQOutput, ...] = ()
    irq_in: tuple[IRQInput, ...] = ()
    hooks: tuple[Hook, ...] = ()
    enabled: bool = True            # DTS status; disabled nodes not built
    provenance: Provenance | None = None
```

| Type/field | Required | Validation |
|---|---|---|
| `MemoryNode.id` | yes | unique among memory nodes and device mmio ids; `base >= 0`, `size > 0`, no uint64 wrap |
| `MemoryNode.kind` | yes | `ram`/`rom` use `Machine.add_ram`/`add_rom`; both take `priority=` and `container=` (U269); base a multiple of 4096 (pyqemu's own `_REGION_ALIGN` mapping granularity, `pyqemu/board.py` `add_ram`/`add_rom`; not the target page size, which in system mode (`target/*/cpu-param.h`) is 1 KiB on avr, 8 KiB on sparc64 (`TARGET_SPARC64`; 4 KiB on 32-bit sparc), or1k and alpha, 16 KiB on tricore, variable on arm only (`TARGET_PAGE_BITS_VARY` with `TARGET_PAGE_BITS_LEGACY` 10, so 1 KiB minimum; ppc and loongarch vary only under `CONFIG_USER_ONLY`) and 4 KiB on the others); size any positive int (U411): QEMU rounds the RAMBlock up to max(host page, `TARGET_PAGE_SIZE`) (`system/physmem.c` `qemu_ram_alloc_internal`), the MemoryRegion keeps the exact size, and a target page the region covers only partly is dispatched as a subpage (TCG then executes from that page one instruction per TB: `get_page_addr_code_hostp` returns -1 for it, `accel/tcg/cputlb.c`, `accel/tcg/translate-all.c` `tb_gen_code`); with `container`, the check is on `base` as the offset in the container, and the container's own address is not checked again, so a container at an unaligned address can place RAM/ROM at an unaligned guest address (pre-existing); `alias` requires `alias_of` resolving to memory/MMIO (an MMIO target holds its device, U268); `container` can hold children and must be machine-owned (a device region container is refused, U268) |
| `MemoryNode.container` | no (None) | the id of another `MemoryNode` of kind `container` in the same `memory` tuple, lowered to the helpers' `container=` (U269); `base` is then the offset inside that container and `base + size` must fit in it. An unknown id is `UnknownReferenceError`; a node of another kind, a self/cyclic containment, or an alias that would contain its own container is `SchemaError`. The lowering creates a container before the nodes inside it. Device MMIO goes into a container through `MMIOMapping.container` |
| `MemoryNode.owner` | no (None) | must be None in v0: every helper-created region is machine-owned (U256), and no helper takes an owner. A device id is a `SchemaError` (U24 validation) until device-owned memory regions exist |
| `views` | no | `ViewNode.id` is a QOM-safe name unique among memory, views, shared memory and device ids; `base` is `"system"` or `None`; `base_priority` is an int32 (D65). The construct lowering calls `Machine.add_view(id, base=base)` before memory and devices; `base_priority` other than -1 is `NotImplementedError` (the W1 board fixes -1). A view is accepted as a `MemoryNode.container`, a `MMIOMapping.container` and a device `LinkRef.view` target |
| `shared_memory` | no | `SharedRAM(id, size)` (D60/D70): QOM-safe id, `size > 0` and a multiple of 4096. Aliases (`MemoryNode.kind == "alias"`) may name it in `alias_of`; the alias window must fit `size` and `read_only` is refused (it is RAM, not ROM). A raw firmware image in an alias of shared memory counts as RAM. Lowered since U356 (D70): `construct.build` requires each id in `Machine.shared_memory` (handed by `Machine.spawn/local(shared_memory=)`) with a window of at least `size` and a size that is a multiple of the host page size (else `SchemaError` before anything is built; 16/64 KiB page hosts need such sizes); one window per memfd and instance (windows are handed by name), creates an unmapped `RAM_FD` backing with `m.add_shared_ram(id, None, size, fd=window)` after the views, and the aliases naming it become the instance's windows |
| `DeviceNode.links` | no | mapping from a QOM link property name to `LinkRef(view=|memory=|device=)` (D66): exactly one field set, a non-empty id, and the target must exist (view, memory/shared memory id, or enabled non-CPU device); a device link cannot target itself or a CPU (`SchemaError`, since the board link value is a `Region`, `View` or `Device`, not a `CPU`), a link name cannot also be in `props`, and only `impl == "qom"` (including CPUs) has link properties. The `"view:<id>"` string is normalized to `LinkRef(view=id)` in the normalization pass (`validate_machine`/`prepare`/overrides). Lowering passes the target wrapper (`View`/`Region`/`Device`) to `Device(...)`/`Machine.add_cpu(...)` before realize; the device topological order creates link target devices first, and the target device of an alias chain ending at a device region is ordered before the linking device (the alias is built on demand before the link) |
| `priority` | no (0) | signed int; overlapping mappings in the same container with equal priority are a `SchemaError` (QEMU's memory core accepts overlap with distinct priorities, `docs/devel/memory.rst:200-219`; the high-level `MMIO.map` rejects an unprioritized overlap, `pyqemu/board.py:790-798`) |
| `BusNode.kind/provider/local_name` | yes | `sysbus` has no provider; any other kind names a QOM bus type and a provider device id, and requires `local_name` (the provider's child bus, `dev.bus(local_name)`; the schema defines no default — missing `local_name` is `SchemaError`, `qemu:D43`). `local_name` on a `sysbus` bus is None or a name |
| `DeviceNode.id/role` | yes | `role=="cpu"` constructs through `m.add_cpu`; `role=="device"`/`"soc"` through `Device` + `m.attach` |
| `impl` | yes before construction | may be `None` only in raw importer output; alias resolution or fallback must set it; `qom` requires `qom_type`, `python` requires `python`, `svd_stub` requires `registers`, `unimp` requires neither |
| `DeviceNode.props` | no | scalar values only for spawn serialization; type/name checked by the Device wrapper before realize (`high-level-api.md:153-191`) |
| `DeviceNode.bus_address` | no | non-MMIO bus address (signed `qemu:D43`, implemented by `qemu:U24`): an int (not bool) in `0..0xffffffff`, needs a non-`sysbus` `bus`, and only `qom` nodes sit on a non-sysbus bus. The bus kind picks the QOM property: `i2c`/`i2c-bus` -> `address` (`I2CSlave`, uint8), `ssi`/`SSI`/`spi` -> `cs` (`SSIPeripheral`, uint8, the chip select). The value must fit uint8; an unsupported bus kind or a sysbus is `SchemaError`, as is a `props` entry for the same property. Set through `Device.props` before attach/realize (type/range checked before QEMU); a taken chip select fails at realize as `ConstructionError` |
| `mmio.region` | yes | non-negative int; must be < device MMIO count after realize; `size` matches the actual region |
| `registers.peripheral` | yes | equals the owning `DeviceNode.id`; duplicate register names after expansion are `SchemaError` |
| `clock_in`, `irq_out/irq_in` | no | every reference resolves; an `impl=="python"` node (signed `qemu:D45`, U303) has no `irq_in` (the runtime GPIO inputs exist since `qemu:U300`, `GPIO_INPUTS`; their IR `irq_in` lowering is the open follow-up `qemu:U310`), has `clock_in`/`clock_out` naming its class's `CLOCK_INPUTS`/`CLOCK_OUTPUTS` (`qemu:U393`; each `clock_in` name checked against the class at `prepare`/build, each `clock_out` value mapped through the local map to an output name, and `clock_in` lowered through `Machine.add_peripheral(clocks=)` connected before realize; a `ClockRef(device=...)` may name a `python` device's output), and declares the `irq_out` it wires (declare only those; a declared output no link uses is accepted with an `IRQ-UNCONNECTED` warning): `IRQOutput(name, line)` with `line` an int sysbus IRQ index (`Device.irq_out[line]`, below `MAX_IRQ_OUTPUTS` and below the class's `IRQ_OUTPUTS`, checked by `prepare` and again at `build`), `name` a local label for links and overrides; a named/`NAME[N]` line or a `gpio`-kind link source on it is `SchemaError`; `svd_stub`/`unimp` have no `clock_in`/`clock_out`/`irq_out`; an `impl=="qom"` node's `clock_in` (the same `ClockRef` resolution, a clock node or a `qom`/`python` device output) names a qdev input clock of its QOM type, checked at build: a name the device lacks is `SchemaError` (`qemu:U454`, not a QEMU abort) |
| `DeviceNode.clock_out` | no | mapping from the device's local output name (key) to its QOM output clock name (value, the name passed to `Device.clock_out()`/`qdev_get_clock_out`; `high-level-api.md:283,308`; `include/hw/core/qdev-clock.h:59-66`). Lowering validates/resolves it at construction with `dev.clock_out(value)` (U24). A `ClockRef.output` names the local output, resolved through this map and defaulting to the same string when no map entry exists (parallels `IRQOutput(name, line)`; signed `qemu:D42`, U284(2)) |
| `enabled` | no (true) | false nodes are skipped; an override cannot silently re-enable without an explicit override |

`DeviceNode.mmio` is the construction mapping; `RegisterBlock.address_blocks`
records the SVD source and is cross-checked against it. A QOM device's
internal MMIO mappings are not duplicated here; the alias table's
`mmio` mapper binds DTS `reg` to its region indices.

`DeviceNode.bus_address` lowering (`qemu:D43`, `qemu:U24`): validated
before QEMU is touched (`SchemaError` for bad type/value, a missing or
`sysbus` bus, an unsupported bus kind, a value over uint8, or a `props`
entry setting the same property). The explicit bus-kind table is
`i2c`/`i2c-bus` -> `address` (I2C slave, uint8) and `ssi`/`SSI`/`spi`
-> `cs` (SSI chip select, uint8). Lowering writes the property through
`Device.props` before the device is attached or realized; a chip
select already taken on the bus fails at realize as
`ConstructionError`. A provided bus (`provider` set) requires its
`local_name`; there is no default.

Firmware validation (`qemu:U285`, `qemu:U24`): an ELF image is checked
for ELF magic, `EI_DATA`, and an `EI_CLASS`/`e_machine` pair in a
fail-closed target table (`arm`, `aarch64`, `i386`, `x86_64`,
`riscv32`, `riscv64` — `pyqemu/construct.py` `_ELF_TARGETS`). A target
the table does not list accepts no ELF image (`SchemaError`); this is a
documented limitation until the table is extended. A raw image needs
`load_address`, must lie in one RAM/ROM node (or an alias of one), and
is refused with a `cpu` at address 0 (the `loader` device cannot set
the PC to 0; leave `cpu` None when the CPU resets there). A `raw` image
may set `offset` (file offset, less than the file size; the loaded size
is `size - offset`), not `load_address_offset`; an `elf` image may set
`load_address_offset`, not `offset`; both offsets are non-negative
64-bit ints. `view`, when set, must name a `ViewNode` (D68); loading
into it is W5. Raw range validation resolves the firmware image's
actual address range against the QEMU flatview of the target address
space (`view=None` is system memory; a named view is its root with the
system-memory base alias at `base_priority` when `base` is `"system"`).
Leaves are rendered in priority order (higher priority first; equal
priority later insertion first) and fill only the gaps left by earlier
leaves: non-terminating containers and aliases are transparent (their
holes do not shadow lower-priority regions), a higher-priority sibling
shadows only its own range (a small overlay does not hide the rest of a
large RAM node), and device `MMIOMapping` regions are leaf regions next
to memory nodes in their container (a device MMIO leaf shadows RAM it
covers at higher or equal precedence). The effective mapping over the
whole firmware range must be one RAM/ROM leaf (or an alias of one);
a range straddling two leaves or covered by a non-RAM leaf is
`SchemaError`. Alias chains accumulate each alias's `alias_offset` and
clip to each alias window while resolving the target container or leaf.
Conservatism: a device MMIO mapping whose size the IR does not state is
skipped in the pure `validate_machine` pass, as by `_overlaps`;
`prepare` re-runs the raw firmware range check after Python peripheral
`REGIONS` and `svd_stub` descriptor sizes are known, but a `qom` MMIO
mapping whose size the IR omits stays skipped. `BootSpec.images` use
the same check (including the `prepare` re-check).

### 2.3 Clocks, interrupts and ports

```python
@dataclass(frozen=True)
class ClockNode:
    id: str
    kind: Literal["source", "derived"]
    hz: int | None = None            # required iff kind == "source"
    source: str | None = None        # parent ClockNode id; required iff derived
    period_mul: int = 1              # clock_set_mul_div multiplier (period * mul / div)
    period_div: int = 1              # divider; must be > 0
    provenance: Provenance | None = None

@dataclass(frozen=True)
class ClockRef:
    clock: str | None = None         # ClockNode id
    device: str | None = None        # or device id ...
    output: str | None = None        # ... and its output clock name

@dataclass(frozen=True)
class InterruptController:
    id: str
    device: str                      # device node id providing the input lines
    num_lines: int                   # > 0
    line_names: tuple[str, ...] = ()
    provenance: Provenance | None = None

@dataclass(frozen=True)
class IRQRef:
    device: str
    line: int | str                  # numbered input/output or named line
    kind: Literal["irq", "gpio"] = "irq"

@dataclass(frozen=True)
class IRQLink:
    id: str | None                   # None only in transient raw importer output;
                                     # normalized IR requires a unique stable id (qemu:D42)
    source: IRQRef                   # device output line
    target: IRQRef                   # controller or device input line
    provenance: Provenance | None = None
    invert: bool = False             # kw-only (qemu:U455): the target sees
                                     # the inverted level (an active-low
                                     # board line); raised when linked,
                                     # re-driven only by the source (which
                                     # must re-drive after a reset)

@dataclass(frozen=True)
class IRQOutput:
    name: str                        # local output name
    line: int | str                  # numbered output or named line

@dataclass(frozen=True)
class IRQInput:
    name: str                        # local input name
    line: int | str                  # numbered input or named line

@dataclass(frozen=True)
class PortDecl:
    name: str
    kind: str                        # D6 typed port kind: mmio, mem, gpio, irq, uart, can, eth
    direction: Literal["in", "out", "inout"]
    provenance: Provenance | None = None
```

Clock rules: a source requires `0 <= hz <= 2**32 - 1`
(`_CLOCK_HZ_MAX`, `pyqemu/board.py:550`); a derived clock requires a
resolving `source`, `period_mul >= 0`, `period_div > 0` (`clock_set_mul_div`
asserts a nonzero divider, `hw/core/clock.c:144-146`; the multiplier is
applied to the period, `include/hw/core/clock.h:347-371`), and no cycle.
`ClockRef` sets exactly one of `clock` or `device`; a device form
requires `output`, which names the providing device's local output and
resolves through its `DeviceNode.clock_out` map, defaulting to the same
string when no map entry exists (parallels `IRQOutput(name, line)`; signed
`qemu:D42`, U284(2)). Clock wiring maps to `m.clock`/`Device.clock_in().connect`
(`pyqemu/board.py:612-683,1462-1478`) and is qdev's clock tree only.
Since `qemu:U393` a device form may name a `python` device's output
(`CLOCK_OUTPUTS`), and a `python` node's `clock_in` is connected through
`add_peripheral(clocks=)` before realize; clock names on a Python node
are validated against the class's `CLOCK_INPUTS`/`CLOCK_OUTPUTS`, and
clock values are whole Hz (`pyqemu/peripheral.py` U393 notes).

`IRQLink.invert` (``qemu:U455``, signed U451 option b) is a bool
(else `SchemaError`); the lowering wires the source to a new IRQ that
drives the target inverted (`IRQ._inverted`, C
`pyqemu_board_irq_invert`: QEMU's `qemu_irq_invert` semantics, the
target raised at creation, plus a strong read-only `target` QOM link
that keeps the target line referenced while the inverter lives; the
inverter stays under `/machine/unattached` until machine teardown, so
`Device.destroy` of the target device is refused while it lives).  A
target that clears its inputs on reset sees the inverted level again
only when the source re-drives it, so such a source re-drives after
reset (`stm32mp1-sdmmc` in its reset exit phase).  The
board, not the device, owns the polarity: the STM32MP157 card-detect
switch is `sdmmc1` `card_inserted` (high = card) inverted onto GPIOB
pin 7 (active low).

Interrupt rules: every `IRQLink` source and target resolves to a device
id; numbered lines are within the device's declared outputs or the
controller's `num_lines`; `kind=="gpio"` is used for auxiliary GPIO
lines (for example EXTI/SYSCFG in STM32F405); a missing link is an error
when the device model requires it, otherwise a warning. Wiring maps to
`IRQOut.connect(device.gpio_in(...))` (`pyqemu/board.py:686-701,857-875`).
A CPU may be an IRQ source only with `kind="gpio"`, `line` an int or a
`NAME[N]` string (for example `0` for a generic timer output, or
`"pmu-interrupt[0]"`); the CPU declares no `irq_out` list, so the line
is validated at build time by `CPU._connect_gpio_out` and a missing
line is `SchemaError` (D67). The line index must fit the C `int` range
(`0 .. 2**31 - 1`, `SchemaError` otherwise, before the Cython call);
lowering calls `CPU._connect_gpio_out(n, name, line)`.
A Python peripheral's declared `irq_out` (signed `qemu:D45`, U303,
superseding the IR side of U230 option B) is a `kind=="irq"` source:
the line is its sysbus IRQ index, below the class's `IRQ_OUTPUTS`
(D44/U217), and the link lowers to `Device.irq_out[n].connect(...)`
exactly as a QOM sysbus source.  Its GPIO inputs (`GPIO_INPUTS`,
`Device.gpio_in(n)`) exist at runtime since `qemu:U300`, but the IR
declares no `irq_in` on a `python` node yet: that lowering is the open
follow-up `qemu:U310`.

`PortDecl` is the only D6 interface in the IR: a named, typed endpoint
with no transport, timing or wire-protocol data. D6 owns the port
vocabulary and `interconnect-protocol.md`; E8/L4 resolves links. No RTC,
synchronization or emulated-time field belongs in `ClockNode` (D5).

### 2.4 Register blocks, registers and fields

```python
@dataclass(frozen=True)
class Access(Enum):
    RO = "ro"
    WO = "wo"
    RW = "rw"
    WRITE_ONCE = "write_once"
    RW_ONCE = "rw_once"

@dataclass(frozen=True)
class WriteAction(Enum):
    MODIFY = "modify"                # normal read/write storage
    W1C = "one_to_clear"
    W1S = "one_to_set"
    W1T = "one_to_toggle"
    Z0C = "zero_to_clear"
    Z0S = "zero_to_set"
    Z0T = "zero_to_toggle"
    CLEAR = "clear"
    SET = "set"

@dataclass(frozen=True)
class ReadAction(Enum):
    READ = "read"
    CLEAR = "clear"                  # clear on read (QEMU cor)
    SET = "set"
    MODIFY = "modify"
    MODIFY_EXTERNAL = "modify_external"

@dataclass(frozen=True)
class AddressBlock:
    base: int
    size: int
    usage: Literal["registers", "buffer", "reserved"] = "registers"

@dataclass(frozen=True)
class EnumValue:
    name: str
    value: int | None                # None only when is_default=True
    description: str | None = None
    is_default: bool = False

@dataclass(frozen=True)
class EnumSet:
    name: str
    values: tuple[EnumValue, ...]
    usage: Literal["read", "write", "read-write"] = "read-write"

@dataclass(frozen=True)
class WriteConstraint:
    kind: Literal["write_as_read", "use_enumerated_values", "range"]
    minimum: int | None = None       # required for range
    maximum: int | None = None       # required for range

@dataclass(frozen=True)
class Field:
    name: str
    lsb: int
    width: int                       # > 0, lsb + width <= register width
    access: Access
    on_read: ReadAction = ReadAction.READ
    on_write: WriteAction = WriteAction.MODIFY
    enum: EnumSet | None = None
    write_constraint: WriteConstraint | None = None
    dim: int | None = None           # raw-import array count; normal form expands
    dim_increment: int | None = None # bits; required when dim is set
    provenance: Provenance | None = None

@dataclass(frozen=True)
class Register:
    name: str
    offset: int                      # absolute byte offset in the peripheral block
    width: int                       # 8, 16, 32 or 64 bits
    access: Access
    reset: int                       # resolved reset value, 0 <= reset < 2**width
    reset_mask: int                  # resolved mask, 0 <= mask < 2**width
    fields: tuple[Field, ...] = ()
    on_read: ReadAction = ReadAction.READ
    on_write: WriteAction = WriteAction.MODIFY
    dim: int | None = None           # raw-import array count; normal form expands
    dim_increment: int | None = None # bytes; required when dim is set
    cluster_path: tuple[str, ...] = ()
    array_index: tuple[int, ...] = ()
    derived_from: str | None = None  # resolved by normalize(); must be None in validated IR
    provenance: Provenance | None = None

@dataclass(frozen=True)
class RegisterBlock:
    id: str
    peripheral: str                  # DeviceNode.id
    endian: Literal["little", "big"]
    width: int                       # default register width in bits (8/16/32/64)
    address_blocks: tuple[AddressBlock, ...] = ()
    registers: tuple[Register, ...] = ()
    provenance: Provenance | None = None
```

Register validation rules:

- `width` in `{8, 16, 32, 64}` matches QEMU's `RegisterInfo` data sizes
  (`include/hw/core/register.h:66-67,77-84`); `register_init_block8/32/64`
  carry the backing data array (`include/hw/core/register.h:188-210`).
- `offset >= 0`; if `address_blocks` exist, every register's byte range
  lies inside one block; registers do not overlap byte ranges in the
  normal form (an overlap is a typed `RegisterConflictError`, not a
  silent first-match); duplicate expanded names are rejected.
- `reset` and `reset_mask` are required in the normal form. The importer
  resolves SVD's device/peripheral/cluster/register cascade; missing
  reset values are a typed error resolved by an explicit override (OC5)
  and are never silently zero.
- `fields` are non-overlapping (`lsb + width <= register width`); field
  names are unique within a register; `access` and actions are explicit.
- `dim`/`dim_increment` are the raw-import array form. `normalize()`
  expands `dim` into concrete registers/fields with deterministic indexed
  names (SVD `%s`/`dimIndex` rule or `name[index]` for hand-written
  IR), records `array_index` and `cluster_path`, and rejects a missing
  stride. `derivedFrom` (register/field/cluster/peripheral/enumerated
  values) is resolved by the importer/or `normalize()`, with cycle and
  missing-target errors; validated IR has `derived_from is None` and all
  inherited attributes populated.
- Access-action mapping to QEMU: `RO`/`W1C`/`COR` correspond to
  `RegisterAccessInfo`'s `ro`/`w1c`/`cor` masks (`include/hw/core/register.h:45-60`;
  `hw/core/register.c:103-124`); other `WriteAction`/`ReadAction`
  values require generated pre/post hooks or a typed unsupported
  diagnostic (section 3.2). `WRITE_ONCE`/`RW_ONCE` are not native
  `RegisterAccessInfo` fields and need an override/hook.
- `enumeratedValues` is metadata for validation/docs; QEMU's Register
  API does not enforce it; `writeConstraint` is metadata unless an
  override/hook enforces it. Neither is silently presented as enforced.

### 2.5 Overrides, hooks and Python implementations

```python
@dataclass(frozen=True)
class Override:
    target: str                      # node, node.registers.REG, node.REG.FIELD,
                                     # DEVICE#HOOK, #HOOK (delete) or
                                     # SECTION.ID (qemu:D38 B, below)
    op: Literal["replace", "merge", "delete", "add"]
    value: Any                       # matching IR element/attribute value
    reason: str                      # recorded in the merge report
    provenance: Provenance

@dataclass(frozen=True)
class PythonImpl:
    class_ref: str                   # "module:ClassName", importable in the child
    init: Mapping[str, int | bool | str | None] = field(default_factory=dict)

@dataclass(frozen=True)
class Hook:
    id: str
    phase: Literal["construct", "runtime"]
    target: str                      # node, register or field path
    callable: str                    # "module:function" or "module:Class.method"
    mode: Literal["construct", "replace", "before", "after", "observe"]
    config: Mapping[str, int | bool | str] = field(default_factory=dict)
    provenance: Provenance | None = None

@dataclass(frozen=True)
class SourceSelection:               # qemu:D40 B: an IR type (pyqemu.ir)
    attribute: str
    source: Literal["dts", "svd", "alias", "override"]   # else OverrideError
    value: Any = None                # required for, only with, "override"

@dataclass(frozen=True)
class SourceMismatch:                # qemu:D40 B: an IR type (pyqemu.ir)
    target: str
    attribute: str
    # 2+ of dts/svd/alias, else ImportMismatchError
    candidates: Mapping[str, Any]
    at: str | None = None
```

`Override` operations: `replace` replaces the target value; `merge`
changes only declared fields; `delete` is an explicit tombstone (does
not silently make a missing target); `add` creates a new element and is
refused if the name exists. Each operation requires a resolving target
(or `add`), a reason and provenance; later overrides on the same target
apply in tuple order and are recorded in the merge report. An override
may select a different implementation (`qom` type, `python`, `svd_stub`,
`unimp`), a property, a register/field/reset/access value, a hook
attachment, IRQ/clock/bus wiring, or a memory mapping; it cannot invent
an alias table entry (that is a schema/alias file edit).

Override target grammar for machine wiring and memory (signed `qemu:D38`
option B, implemented by `qemu:U278`; `pyqemu/overrides.py` module
docstring):

- **Machine-level targets.** `SECTION.ID`, where `SECTION` is the
  `MachineIR` tuple holding the element — `memory` (`MemoryNode`),
  `views` (`ViewNode`), `shared_memory` (`SharedRAM`), `buses`
  (`BusNode`), `clocks` (`ClockNode`), `controllers`
  (`InterruptController`), `irq_links` (`IRQLink`) — and `ID` its whole
  `id` (dots allowed: `memory.bank.0`). The same string is the
  merge-report path; the report `kind` is `memory`, `view`,
  `shared_ram`, `bus`, `clock`, `controller` or `irq_link`. The
  `boot` singleton target is written `boot` (no `.ID`): `add` creates
  it when absent, `replace`/`merge`/`delete` need it, and its report
  path and kind are `boot`; a device named `boot` makes the target
  ambiguous (`OverrideError`). Machine `props`, `firmware`, `ports`,
  `hooks` (except a machine hook `delete`) and a device's `enabled`
  are not targets.
- **Anonymous IRQ links.** An `IRQLink` with `id=None` is transient
  raw-importer output only. Importers assign deterministic stable ids to
  generated links, derived from the DTS source node path/label and line,
  unique and with no ordering dependence; the normalized definition
  rejects an anonymous link as `SchemaError` (signed `qemu:D42`,
  U284(3)). An anonymous link is not override-addressable: an `add` or
  `replace` whose link has no id stays `OverrideError` (as implemented by
  `qemu:U278`), and a link is changed by its stable id, in its DTS
  source, or through the devices' `irq_out`/`irq_in` merge.
- **No precedence between namespaces.** Every reading of a target
  (device, register, field, machine element) is tried, as for
  registers; a target with two readings (a device `clocks` with a
  register `CTRL` and a clock `CTRL`, or a device whose id is
  `memory.flash` next to a memory node `flash`) is ambiguous,
  `OverrideError`, as is a section that repeats an id. An `add` is
  checked only within its own namespace (the value's type selects it);
  a collision it creates surfaces when a later target reads both ways.
- **Device wiring.** A device's `clock_out` (mapping update), `links`
  (mapping update: a value `LinkRef` or `"view:<id>"` sets/replaces a
  link; `None` deletes a declared link, and deleting a missing link is
  `OverrideError`), `bus` and `bus_address` (plain values; None means
  the system bus or no address; `bus_address` follows the D43 bus-kind
  lowering of section 2.2) are device `merge` keys, or part of a device
  `replace`/`add`; there is no sub-target (`#` stays the hook
  separator). `add`/`replace` normalize link sugar and check the
  `LinkRef` one-field rule.
- **`#` is reserved.** `#` is rejected in every element id — device,
  register, field and machine-level ids — so every element is
  addressable; importers sanitize any `#` at import and record
  provenance (signed `qemu:D42`, U284(4)). A machine-level element an
  `add`/`replace`/`merge` produces with `#` in its id is `SchemaError`
  (no target could name it: a non-`add` target with `#` is a hook path).
  The schema rule is settled and implemented by `qemu:U24`: the
  validation pass rejects `#` in device, register (including cluster
  path), field, block and hook ids, and the `qemu:U278` override check
  rejects it on machine-level ids and every element an override
  creates.
- **Operations.** `replace` (an element of the section's type, which
  may rename it unless the new id exists in the section), `merge`,
  `delete` (no cascade: no hook targets a machine element, and
  references to it are left dangling, as for U279: reported by the
  reference check below when the referring element was touched, else
  by U24) and `add` (target
  `SECTION.ID` of the value's type and id; an existing id is
  `OverrideError`). Machine tuples keep their order: `replace`/`merge`
  in place, `delete` removes, `add` appends.
- **Merge allowlists** (OC8 rule: explicit keys only; `id` is identity,
  changed only by `replace` or `delete`+`add`; any other key, including
  a node's `kind`, a memory node's `owner` and `provenance`, is
  `OverrideError`): memory `base`, `size`, `priority`, `container`,
  `alias_of`, `alias_offset`, `read_only`; view `base`,
  `base_priority`; shared RAM `size`; boot `mode`, `entry_cpu`,
  `images`, `direct`; clock `hz`, `source`, `period_mul`,
  `period_div`; bus `provider`, `local_name`; controller `device`,
  `num_lines`, `line_names`; IRQ link `source`, `target`; device, in
  addition to the OC8 keys, `clock_out`, `links`, `bus`,
  `bus_address`. The OC8 device, register and field keys are
  unchanged.
- **Provenance and report.** Every changed or added element gets the
  override's provenance; the `MergeEntry` shape is unchanged (`prior`,
  `prior_source`/`prior_provenance` the element's own — a machine
  element has no enclosing one —, `result`, `keys`, `reason`,
  `superseded` by path and kind, `cascade=None`).
- **Errors.** Override shape, unresolved/ambiguous target, wrong element
  type, identity or non-allowlisted key, duplicate add, missing delete,
  anonymous link or empty id on `add`: `OverrideError`. The error class
  follows what is wrong, not where it was caught (signed `qemu:D42`,
  U284(1); implemented by `qemu:U278`): override target/op/allowlist
  mistakes and anonymous-link or empty-id misuse are `OverrideError`; a
  value that produces invalid machine IR is `SchemaError`, even when it
  came from an override (bad values of the OC8 keys stay `OverrideError`,
  those of the D38 targets are `SchemaError`). The value of
  every machine element an
  `add`/`replace`/`merge` produces, and the wiring of a device an
  `add`/`replace`/wiring merge produces, is checked at once against the
  rules of sections 2.2/2.3 (no `#` in a machine-level id at this check —
  the schema rule bans `#` in every element id, section above; memory
  `kind`, `base >= 0`, `size > 0`, no uint64 wrap, int `priority`,
  `container` None or an id, `owner` None in v0, `alias_of` iff
  `alias` (then an id), `alias_offset >= 0`, bool `read_only`; clock
  source
  `0 <= hz <= 2**32 - 1` without `source`, derived with `source` and
  without `hz`, `period_mul >= 0`, `period_div > 0`; `sysbus` without
  and other buses with a provider; `num_lines > 0`, names in
  `line_names`; `IRQRef` device id, line `>= 0` or a name,
  `irq`/`gpio`; `clock_out` local output names to QOM output clock names
  (section 2.2), `bus` an id or None, `bus_address` None or uint64; a
  view's `base` `"system"` or None and int `base_priority`; shared RAM
  `size > 0`, multiple of 4096; `BootSpec`/`DirectBoot` shape; and a
  `LinkRef` one-field rule with a non-empty id): a violation is
  `SchemaError`. After
  the last override, the references of each such element that still
  exists are resolved against the final machine (so the order of the
  adds does not matter): memory `container` (a memory node or a view)
  and `alias_of` (a memory node, shared memory or a device), a derived
  clock's `source`, a bus's `provider`, a controller's `device`, an IRQ
  link's source and target devices, a device's `bus` and link targets
  (view, memory/shared memory or device), and a boot's `entry_cpu` and
  image `cpu`/`view`. An unresolved one is
  `UnknownReferenceError`, including a touched element that names one
  a `delete` or rename removed (locator: the last override that touched
  the *referring* element, not the one that removed or renamed the
  target: after a device rename, a touched bus, controller or IRQ link
  still naming the old id is reported at its own override); a
  `container` that is not of kind `container` (a view is accepted), and
  a container or clock-source cycle, are `SchemaError`.
- **Validation pass (`qemu:U24`, implemented by `qemu:U285`).**
  References from elements no override touched (including the dangling
  references a `delete` or rename leaves in such untouched elements);
  the alias rules of section 2.2 that U278 accepts: an alias of itself,
  an `alias_of` cycle, and an alias that would contain its own container
  (section 2.2 makes the last a `SchemaError`); the OC8 keys'
  references (`clock_in`, `mmio.container`), line numbers against a
  controller's `num_lines` or a device's outputs, the 4 KiB RAM/ROM
  base alignment (pyqemu's `_REGION_ALIGN`, not the target page size;
  the board helpers check it; since U411 the size is any positive
  int), container fit, overlaps,
  duplicate ids; the rejection of an anonymous `IRQLink` (section above;
  importers must assign stable ids); the `#` check for device, register
  and field ids (importers sanitize at import); the resolution of
  `DeviceNode.clock_out` values (defined in section 2.2; resolved with
  `dev.clock_out(value)` at construction); `DeviceNode.bus_address`
  lowering and provider bus `local_name` (section 2.2, `qemu:D43`); the
  ELF `EI_CLASS`/`e_machine` fail-closed target table (section 2.2;
  unlisted targets reject ELF firmware with `SchemaError`); the
  `ViewNode`, `SharedRAM`, `DeviceNode.links` (`LinkRef` one-field
  invariant and target ids) and `BootSpec`/`DirectBoot` rules of
  sections 2.1/2.2 (D65, D66, D69, D70); the CPU-source `kind="gpio"`
  rule (section 2.3; its line index is checked at build); and the
  normalization of `"view:<id>"` link sugar. These rules are signed in
  `qemu:D42`/`qemu:D43`/`qemu:D65`/`qemu:D66`/`qemu:D69`/`qemu:D70`
  and implemented by `qemu:U24`/`qemu:U349`.
- **`RegisterSchemaError`.** No D38 target carries a register block, so
  none raises it: a wiring merge leaves `registers` untouched and
  unvalidated, and a bad block (for example a 12-bit register) is still
  `RegisterSchemaError` from the SVD importer or
  `pyqemu.regblock.descriptor`, as before U278.

`SourceSelection` and `SourceMismatch` (OC8, section 4.3) are IR value
types of `pyqemu.ir` (signed `qemu:D40` option B, implemented by
`qemu:U279`); `pyqemu.overrides` re-exports the same class objects.
They are frozen like every IR value (`SourceSelection.value` recursively,
`SourceMismatch.candidates` a `FrozenMap`) and check their own shape when
built, as the comments above say.

Hook deletion and the delete cascade (signed `qemu:D40` option B,
implemented by `qemu:U279`; `pyqemu/overrides.py` module docstring):

- A hook is an override target of `delete` only. Its path is
  `DEVICE#HOOK_ID` for a hook in `DeviceNode.hooks` and `#HOOK_ID` for
  a machine-level hook (`MachineIR.hooks`); the same form is its
  merge-report path (and that of a device hook `add`, which still
  targets the device id). A missing device or hook, a path without a
  hook id, and a path that names several hooks (an IR that repeats an
  id in one owner) are `OverrideError`; `replace`/`merge` of a hook and
  a machine-level hook `add` stay refused in v0 (delete and re-add a
  device hook instead). The entry has `kind="hook"`, `prior` the hook,
  `prior_provenance` the hook's own, else its owning device's (none for
  a machine hook), and `result=None`.
- Deleting a device, register or field cascades to hooks only. Every
  hook of the machine or of any device whose target, resolved before
  the delete, is the deleted element or lies inside it is deleted with
  it; for a device, every hook it owns goes too. A hook whose target is
  ambiguous goes when any reading is affected, so no hook silently binds
  to another element afterwards (a bare register name can match a
  clustered register once the exact one is gone). Each cascaded hook
  gets its own merge-report entry right after the delete's entry, with
  the same `index`, `target`, `reason` and `provenance`, `op="delete"`,
  `kind="hook"`, its hook path, and `cascade` set to the canonical path
  of the deleted element (`None` on every other entry). The order is
  fixed: machine-level hooks in tuple order, then device hooks in
  device and tuple order.
- IRQ links, clock and bus references, controllers and memory mappings
  (`alias_of`, containers) do not cascade: a dangling link is reported
  by the U278 reference check when the referring element was touched by
  an override, else it stays for the validation pass. A `replace`
  cascades nothing.
- Supersession compares the path and the `kind`, because a selection
  entry path (`node#attribute`) and a hook path share one form.

Per-register diagnostics for non-native register rules (signed
`qemu:D40` option B, implemented by `qemu:U279`): a register or field
whose access or action has no QEMU Register API mask and no runtime
`replace` hook over its bits is no longer one whole-block
`RegisterSchemaError`. It gets a `Diagnostic("warning",
"REG-UNMODELLED", at, message)` with `at` the field path
(`node.REG.FIELD`) or, for the bits no field covers, the register path
(`node.registers.REG`); the register becomes *unmodelled* and the rest
of the block is built. The register is the unit of the fallback,
because the C block applies its masks per register: the descriptor
leaves it out, so the C block answers it as an uncovered access (D3/OC2:
read 0, write ignored, rate-limited `LOG_GUEST_ERROR`, `MEMTX_OK`), and
`RegisterDispatcher` answers it the same way with an `AccessResult`
carrying a `REG-UNMODELLED` warning at the register path. An unmodelled
register stores no value and runs none of its runtime hooks; each such
hook gets a `REG-HOOK-UNBOUND` warning (at the hook's target path) and
is not imported. Overlapping registers stay one whole-block
`RegisterConflictError`. The diagnostics are
`RegisterDispatcher.diagnostics`, `pyqemu.overrides.register_rules(...)`
(`RegisterRules.masks`, `.diagnostics`, `.unmodelled`; `register_masks`
keeps its signature and returns the modelled masks only) and
`RegBlockDescriptor.diagnostics`, in register offset order (fields in
declaration order, then the uncovered bits), hook warnings last.

`Hook` phases (signed `qemu:D43`, implemented by `qemu:U24`):

- **construct**: a construct-phase hook has `mode="construct"` and runs
  once, as `construct(ctx)`, during `build(m)` just before its target
  device is lowered (older construct-phase modes `before`, `merge`,
  `replace`, `after` and `observe` are `UnsupportedHookError`). `ctx`
  is a `pyqemu.construct.ConstructContext` with fields `machine`
  (`pyqemu.board.Machine`), `construction` (the `Construction` so far,
  so devices built earlier are available), `hook` (the IR `Hook`),
  `binding` (its `HookBinding`), `node` (the target `DeviceNode`, with
  earlier hooks' mappings applied), `device` (the unrealized `Device`
  an earlier hook constructed, else None) and `config` (a dict copy of
  the hook's `config`). Its return decides the lowering:
  - `None`: the normal lowering proceeds;
  - a `Mapping`: updates QOM `props` for a `qom` node or `python.init`
    for a `python` node (values int, bool, str, plus None for `init`);
  - a `pyqemu.board.Device` (only for a `qom` node): the hook's
    unrealized, unparented device, used instead of
    `Device(qom_type, **props)`; the lowering still wires, attaches,
    maps and resolves its `clock_out` (the hook must not attach or map
    it);
  - anything else is `SchemaError`.
  Several hooks on one device run in plan order (machine-level hooks
  then device hooks, in tuple order); mappings add up, each sees the
  earlier mappings, a mapping or second device after a hook
  constructed the device is `SchemaError`, and `None` is always fine.
  Construct hooks target only `qom`/`python` non-CPU devices
  (`prepare` rejects registers, fields, `svd_stub`, `unimp` and CPU
  targets with `UnsupportedHookError`); `validate_hooks` stays the
  permissive U23 layer (it checks hook shape and the D43 mode rule),
  while `construct.prepare` applies the construction target rules.
  Callables are import paths and config is scalar so `Machine.spawn` can
  pass them (`high-level-api.md:357-361`).
- **runtime**: valid when the target device has `impl=="python"` (a
  `PyPeripheral` method: `read`, `write`, `reset`, `realize`,
  `unrealize`; `pyqemu/peripheral.py:248-279` and
  `python-peripheral-api.md:734-812`) or when it targets a register or
  field on a C/`svd_stub` block (OC6-B, an explicit D18 exception).
  Per-register/field hooks use the same boundary and must leave the
  no-hook C fast path unchanged; their implementation includes a
  callback-cost measurement. Python peripheral callbacks run with the
  BQL and GIL held, may touch only their own instance state and pure
  Python helpers, never call QEMU/wrappers, catch `BaseException` at the
  C boundary, and return `MemTxResult` errors
  (`pyqemu/peripheral.py:23-56,83-113`; D4 `.agents/decisions.md:144-157`).
  The class declares `REGIONS` (`MMIORegion` descriptors,
  `pyqemu/peripheral.py:174-230`); `DeviceNode.mmio` maps region indices
  onto addresses and must agree with the class's regions. `reset(kind)`
  is a required override; `realize()` is rollback-safe; `unrealize()`
  is called once after a successful realize; the device is not
  migratable in v0 (`pyqemu/peripheral.py:35-56`).
- `mode` on a runtime hook is `replace`/`observe`/`before`/`after` for
  method-level behaviour; runtime `mode="construct"` and the old
  `merge` mode are `UnsupportedHookError` (`qemu:D43`). Per-register/
  field runtime Python hooks inside a C/`svd_stub` block are allowed
  under OC6-B, using the same BQL/GIL/no-exception boundary and a
  callback-cost measurement.
- **Hook-state migration** (signed `qemu:D41` option C, implemented by
  `qemu:U280`; section 7, "U280 D41 C hook-state migration"). A
  register/field runtime hook on a C/`svd_stub` block migrates the part
  of its `ctx.state` its callable declares with
  `pyqemu.regblock.migrate_state(key=type, ...)` (types `int`, `bool`,
  `str`, `bytes`); the IR `Hook` is unchanged. The declaration is part
  of the block's descriptor fingerprint (another declaration refuses
  the stream). At save, a declared hook's state must hold only declared
  keys of the declared types, else the save fails (`HookStateError`);
  at load, after the block's registers, the declared state is restored
  all or nothing (a malformed, oversized or foreign hook state fails
  the load and leaves the hooks' state unchanged). A hook without a
  declaration starts fresh on the destination, as after a reset. A
  Python peripheral (`impl=="python"`) stays unmigratable.

### 2.6 Alias table schema

The alias table is data (possibly a Python module constant) mapping a
DTS `compatible` string to an implementation and small mappers. It is
not edited inside QEMU and is versioned with the L3 machine definition
(adoption rule, `pyqemu-adoption-plan.md:225-232`; R1 cost centre,
`pyqemu-adoption-plan.md:384`).

```python
@dataclass(frozen=True)
class PropExpr:
    value: int | bool | str | None = None
    source: str | None = None        # "dts:<path>" / "svd:<path>"; None = literal

@dataclass(frozen=True)
class MMIOMapper:
    region: int                      # sysbus MMIO index
    base_from: str = "dts:reg"       # DTS/SVD source expression
    size_from: str | None = "dts:reg"
    priority: int = 0
    container: str | None = None

@dataclass(frozen=True)
class IRQMapper:
    output: int | str                # device output line
    controller: str | None = None    # device/controller id
    target_line_from: str | None = "dts:interrupts"
    cells: str | None = None         # named construction-time decoder hook

@dataclass(frozen=True)
class ClockMapper:
    input: str                       # device input clock name
    source_from: str = "dts:clocks"
    name_from: str | None = "dts:clock-names"
    period_mul: int = 1
    period_div: int = 1

@dataclass(frozen=True)
class AliasEntry:
    compatible: str
    impl: Literal["qom", "python", "svd_stub", "unimp"]
    qom_type: str | None = None
    python: PythonImpl | None = None
    props: Mapping[str, PropExpr] = field(default_factory=dict)
    mmio: tuple[MMIOMapper, ...] = ()
    irq: tuple[IRQMapper, ...] = ()
    clocks: tuple[ClockMapper, ...] = ()
    hooks: tuple[Hook, ...] = ()
```

Validation: exact `compatible` match; duplicate keys are
`AliasLookupError`; `qom` requires `qom_type`, `python` requires
`python`, `svd_stub` requires a matched SVD block, `unimp` requires
neither; mapper expressions must resolve or be a named construction-time
hook; a mapper's expected base/size/IRQ is cross-checked with DTS/SVD
(section 3.2). `props` are set through `Device.props` before realize
and are validated by the wrapper (`high-level-api.md:153-191`).

### 2.7 Validation, diagnostics and error taxonomy

Validation is a pure-Python pass before construction (and again before
spawn); it returns typed diagnostics and raises typed errors, never
silent defaults:

| Condition | Error (uncaught means fail) |
|---|---|
| wrong type, missing required field, bad range, arithmetic wrap | `SchemaError` |
| duplicate id/name in one namespace | `DuplicateNameError` |
| unresolved device/bus/clock/IRQ/register/alias reference | `UnknownReferenceError` |
| overlapping memory/MMIO mapping or register byte range at equal priority | `AddressOverlapError` / `RegisterConflictError` |
| unknown `compatible`, unresolved alias, ambiguous alias match | `AliasLookupError` |
| bad `Override` target/op, merge conflict, duplicate add, invalid delete, anonymous-link or empty-id misuse | `OverrideError` |
| DTS/SVD/alias base, size, IRQ or name mismatch | `ImportMismatchError` (`svd.cross_check`, and alias `IRQMapper.controller` vs decoded DTS); malformed/unsupported alias mapper expressions or missing DTS property for a mapper are `DtsCompileError` |
| malformed/unsupported SVD structure or semantic feature | `SvdSchemaError` / `UnsupportedSvdFeature` |
| malformed DTS input, `cpp`/`dtc` failure, invalid/too-deep FDT, malformed/unsupported alias mapper expression or missing `dts:` property | `DtsCompileError` |
| unresolved `derived_from`, cycle, missing `dim_increment` | `NormalizeError` |
| missing or mismatched input hash/licence metadata | `ProvenanceError` |
| runtime hook on an `unimp`/unsupported target or mode | `UnsupportedHookError` (a Python `irq_out` is valid since `qemu:D45`) |
| missing resolved reset/reset_mask or illegal field/action combination | `RegisterSchemaError` (an access/action with no Register API mask is a per-register `REG-UNMODELLED` diagnostic instead, `qemu:D40` B, section 2.5) |

Error-class rule (signed `qemu:D42`, U284(1); implemented by
`qemu:U278` for overrides): the class follows what is wrong, not where
it was caught. An override's bad target, operation or allowlist key, and
anonymous-link or empty-id misuse, are `OverrideError`; a value that
produces invalid machine IR is `SchemaError`, even when it came from an
override (bad values of the OC8 keys stay `OverrideError`, those of the
D38 targets are `SchemaError`).

`Diagnostic(severity, code, at, message)` records warnings and errors with
a locator (DTS path/label, SVD XML path or override locator). Warnings
do not change guest-visible state; anything that would change it is an
error unless an explicit override supplies the value. The D3
warn-not-fault fallback of section 4.4 is an explicit exception: an
uncovered or unmodelled register reads 0 and ignores writes, reported as
a `REG-UNMODELLED` warning (section 2.5), and it does not fail
construction. `build(m)` must surface `RegBlockDescriptor.diagnostics`
(return or attach, `qemu:U283`) and must not fail on them (signed
`qemu:D42`, U282; section 7). Construction-time
failures follow the existing high-level error model: a `build(m)` error
becomes `ConstructionError`, and a realize failure is `RealizeError`/D26
(`high-level-api.md:240-291,451-478`). No path calls `error_fatal` or
`error_abort` from Python (D11 `.agents/decisions.md:80-89`).

## 3. SVD import mapping and input catalogue

### 3.1 SVD elements to IR

The SVD importer (`qemu:U22`) reads only pinned inputs from the
catalogue (D22) and produces normalized `RegisterBlock`s plus
diagnostics. SVD has no clock tree, pin mux or DMA lines; DTS and SVD
complement each other and both state base address and IRQ, giving the
cross-check (`pyqemu-adoption-plan.md:163-176`).

| SVD element | IR target | Rule |
|---|---|---|
| `<device>/<name>`, `<version>`, `<description>`, `<vendor>` | provenance/metadata; `SourceRef` | recorded; no runtime effect |
| `<device>/<width>` | `RegisterBlock.width` | bits 8/16/32/64; other values `UnsupportedSvdFeature` |
| `<device>/<endianness>` | `RegisterBlock.endian` | `little`/`big`; validate against target/device |
| `<device>/<cpu>` | metadata/diagnostic | not used to construct a CPU; CPU comes from DTS/alias/CPU props (`high-level-api.md:90-110`) |
| `<peripheral>` | `DeviceNode` join by base, plus `RegisterBlock` | base-address join is primary (R3, `pyqemu-adoption-plan.md:386`); name match is a diagnostic hint |
| `<peripheral>/<baseAddress>` | `DeviceNode.mmio[].base` / `AddressBlock.base` | must agree with DTS `reg` and the alias mapper; mismatch `ImportMismatchError` |
| `<peripheral>/<addressBlock>` | `AddressBlock(base,size,usage)` | multiple blocks recorded; register range check uses them |
| `<peripheral>/<interrupt>/<name>,<value>` | IRQ metadata / cross-check | name+number compared with DTS through the alias interrupt mapper; mapping to controller needs DTS/alias topology |
| `<peripheral>/<registers>` | `RegisterBlock.registers` | inherited width/access/reset per SVD cascade |
| `<cluster>` | register entries + `cluster_path` | offsets concatenate; `dim` on a cluster expands the same way as on a register |
| `<register>` | `Register` | name/offset/width/access/reset/fields; `<addressOffset>` is element base before cluster/dim offsets |
| `<register>/<size>` | `Register.width` | SVD default cascade resolved; bits 8/16/32/64; wider than 64 is `UnsupportedSvdFeature` |
| `<access>` (register/field) | `Access` | `read-only`→`RO`, `write-only`→`WO`, `read-write`→`RW`, `writeOnce`→`WRITE_ONCE`, `read-writeOnce`→`RW_ONCE`; absent inherits cascade |
| `<resetValue>`, `<resetMask>` | `Register.reset`, `reset_mask` | cascade device→peripheral→cluster→register; value masked to width; missing value is OC5 (never silent zero) |
| `<fields>/<field>` | `Field` | `<bitOffset>`/`<lsb>`/`<bitWidth>`/`<msb>` normalized to `lsb`,`width`; field access inherits register if absent |
| `<enumeratedValues>` | `Field.enum` (`EnumSet`, `EnumValue`) | names/values/descriptions; `isDefault` catch-all; shared sets resolved by `derivedFrom` |
| `<writeConstraint>` | `WriteConstraint` metadata | `writeAsRead`, `useEnumeratedValues`, `range`; QEMU Register API does not enforce it; recorded and warned |
| `<modifiedWriteValues>` | `Register/Field.on_write` | map `oneToClear`→W1C, `oneToSet`→W1S, `oneToToggle`→W1T, `zeroToClear`→Z0C, `zeroToSet`→Z0S, `zeroToToggle`→Z0T, `clear`→CLEAR, `set`→SET, else MODIFY; unsupported values need hook/override |
| `<readAction>` | `Register/Field.on_read` | `clear`→CLEAR (QEMU `cor` mask); `set`/`modify`/`modifyExternal` need hook/override or typed diagnostic |
| `<dim>`, `<dimIncrement>`, `<dimIndex>`, name placeholder | expanded `Register`/`Field` elements + `array_index` | `dim > 1` requires an explicit increment; expand deterministically at normalize; record `array_index`; no unresolved `dim` in validated IR |
| `<derivedFrom>` | resolved attributes + provenance | peripheral, cluster, register, field and enumerated-values bases; copy base then apply local overrides; cycles, missing targets and depth overflow are `NormalizeError`; `derived_from` cleared in normal form |

The dialect covers the CMSIS-SVD subset used by the reference inputs:
common device/peripheral/register/field metadata, `addressBlock`,
`interrupt`, `dim`/`dimIncrement`, `cluster`, `derivedFrom`,
`enumeratedValues`, `writeConstraint`, `modifiedWriteValues` and
`readAction`. Gaps and known vendor variance (R15,
`pyqemu-adoption-plan.md:398`) are surfaced, not guessed:

- `dim` on clusters/fields/enumerated sets is expanded by the same rule
  as registers; if the name has no placeholder, the import uses
  `name[index]`/`name[index]` for fields and records a warning.
- Register/cluster arrays whose stride overlaps another register or
  block are `RegisterConflictError`.
- `alternateGroup`/`alternateRegister`, `protection`, vendor XML
  extensions and unknown elements are ignored metadata with a warning
  in the default profile; whether they are fatal is OC5.
- `.svd.gz` is optional (Renode's parser gunzips, `renode-model.md:118`);
  v0 may require uncompressed `.svd` and report `UnsupportedSvdFeature`
  for gzip.
- `writeConstraint` is never silently reported as enforced; enforcement
  needs an L3 hook or is only a fixture expectation.
- `<cpu>` metadata is diagnostic only; CPU props come from DTS/alias.
- No SVD feature creates a clock, pin mux, DMA or memory-size node.

### 3.1.1 Real-file rules (resolved 2026-12-19)

The pinned STM32F405 SVD (D22) exercised the importer gaps below; the
user resolved them on 2026-12-19 from the U22 (`qemu:U22`) findings
`qemu:U263` and `qemu:U264` (D3, D22). They extend, not replace, the
section 3.1 mapping and OC5.

- **Access from fields** (`qemu:U263`): when no `<access>` exists
  anywhere in the device→peripheral→cluster→register cascade, the
  register access is inferred from the fields' explicit access: a
  uniform field access takes that access, a mixed set (without a
  write-once access) becomes `RW`, and each field keeps its own access.
  The inference records warning `SVD-ACCESS-FROM-FIELDS`; if any field
  states no access either (or the mix involves `writeOnce`/
  `read-writeOnce`), the import raises `RegisterSchemaError` — no
  silent default. The pinned STM32F405 SVD has 90 register definitions
  (118 with derived copies) in this state, all mixed (inferred `RW`).
- **Alternate views** (`qemu:U264`): registers carrying
  `alternateRegister`/`alternateGroup` stay out of the normal-form
  `RegisterBlock.registers` and are listed in `SvdPeripheral.alternates`
  with warning `SVD-ALTERNATE-REGISTER` (an L3 override selects one).
  An `alternateRegister` must overlap the normal-form register of the
  same cluster it names; an `alternateGroup`-only register that
  overlaps no normal-form register is `SvdSchemaError`. The pinned file
  has 16 alternate views (23 with derived copies). Amended 2026-12-25
  (user, `qemu:U368`): an `alternateRegister` naming no normal-form
  register of its cluster is unresolved, not an error: the register
  stays in the normal form at its document position with warning
  `SVD-ALTERNATE-UNRESOLVED`, and the normal-form checks apply to it
  (the pinned ST `STM32MP157x.svd` v1.7 has one, `ETH_DMA`
  `ETH_DMAC0CARxDR` naming `DMAC1CATxDR`). An empty
  `<alternateRegister/>` names nothing and remains an alternate view
  (it must overlap a normal-form register, else `SvdSchemaError`);
  `tests/pyqemu/test_svd.py` covers both cases.
- **Duplicate interrupts** (`qemu:U264`): an exact repeat (same name
  and value) is dropped with warning `SVD-DUPLICATE-INTERRUPT` (as
  STM32F405 lists `EXTI9_5` twice); the same name with a different
  value is `DuplicateNameError`.
- **Derived elements** (`qemu:U264`): a derived element copies the
  base's elements/attributes (including `dim`/`dimIncrement`/`dimIndex`
  and `alternateRegister`/`alternateGroup`), then applies local
  overrides (a local tag replaces the base children of that tag);
  diagnostics for a derived element locate the local element. A `dim`
  element whose name has no `%s` placeholder expands as `name[index]`
  with warning `SVD-DIM-NO-PLACEHOLDER`. Derived peripherals copy
  register blocks but do not inherit the base's `<interrupt>` elements;
  when the base declares interrupts and the derived peripheral declares
  none, warning `SVD-INTERRUPTS-NOT-INHERITED` is recorded.
- **Endianness is never guessed**: `RegisterBlock.endian` comes from
  `<cpu>/<endian>` or a device-level `<endianness>`; the two
  disagreeing is `SvdSchemaError`, as is a `<cpu>` with no `<endian>` or
  a file stating no endianness anywhere, unless the caller passes an
  explicit `default_endian` (recorded with warning `SVD-ENDIAN-CALLER`;
  an invalid `default_endian` argument is `SchemaError`).
  `selectable`/`other` are `UnsupportedSvdFeature` and any other unknown
  endian value is `SvdSchemaError`.
- **Actions needing hooks** (`qemu:U264`): `readAction`
  `set`/`modify`/`modifyExternal` and write actions outside
  MODIFY/W1C (and the write-once accesses) are recorded in the IR with
  warning `SVD-ACTION-NEEDS-HOOK`/`SVD-ACCESS-NEEDS-HOOK`, not an
  error; the consumer (U23/U257) attaches a hook or override or
  refuses. An unknown action token is `SvdSchemaError`. An explicit
  write action or `writeConstraint` on a read-only register or field,
  and an explicit read action on a write-only element, raise
  `RegisterSchemaError`.
- **`writeConstraint` is metadata only**: it is validated and recorded
  with warning `SVD-WRITE-CONSTRAINT` on a field (a register-level
  constraint has no IR slot and is dropped with
  `SVD-WRITE-CONSTRAINT-DROPPED`), and is never reported as enforced
  (section 3.1, OC5).

### 3.2 Cross-check policy (D18, D22, R3)

Join DTS/SVD/alias by **base address** (R3: match by base, mismatch
report, explicit precedence; `pyqemu-adoption-plan.md:386`); normalized
names are secondary hints. The report is a list of typed `Diagnostic`s;
a mismatch is never resolved by silently picking one source:

| Check | Mismatch result |
|---|---|
| SVD `<baseAddress>` vs DTS `reg` base | `ImportMismatchError`; an explicit L3 override/source choice is required |
| SVD `addressBlock` size vs DTS `reg` size | error if a register lies outside the DTS window, warning for a smaller SVD block; both recorded |
| SVD `<interrupt>` number/name vs DTS `interrupts` decoded through the alias table | error on number/controller mismatch; warning on name-only drift; needs alias mapper (R1) |
| alias table expected base/size/MMIO index vs DTS/SVD | error; base/size via `svd.cross_check` and alias `IRQMapper.controller` vs decoded DTS at import are `ImportMismatchError`; malformed/unsupported mapper expressions and missing DTS properties are `DtsCompileError`; alias wins only with an explicit override |
| SVD peripheral with no DTS node | no silent device creation: diagnostic; OC9 decides whether an explicit `svd_only`/`--from-svd` import creates an `svd_stub` |
| DTS node with no SVD | normal; the QOM model/alias handles it, or fallback `unimp` |
| two SVD peripherals at the same base/overlapping blocks | `SvdSchemaError` / `ImportMismatchError` |
| SVD register metadata vs bindings-side synthetic header constants (D24 amendment, `U105`) | cross-check report for devices both cover; U22/U105 reconciles; no silent value replacement |

The alias table declares its own mappers, so an alias entry can fail
before construction if it expects a different base/size/IRQ than the
IR carries. R1's binding-specific cell decoding lives in named Python
mapper hooks (construction-time) or data; R19's hand-patched inputs are
pinned by hash so a bad input is reproducible.

**Implementation status (qemu:U354, E5 W2 follow-up):**
`pyqemu.svd.expectations_from_dts(DtsImport)` builds the
`PeripheralExpectation`s from each imported device's alias-applied
`MMIOMapping` for its lowest sysbus region (falling back to the first
decoded DTS `reg`) and the `IRQExpectation`s from the decoded
interrupts (`number` in the binding/SVD space; `controller` the decoded
controller id already checked against `IRQMapper.controller`).  It
leaves `svd_only` and the SVD-side controller id to the caller and
raises `ValueError` for a container-relative `MMIOMapping` (its base is
not absolute until construct/override memory resolution, W4).
`tests/pyqemu/test_dts.py` uses it instead of a test-local builder.
Invoking `svd.cross_check`
from construct/board lowering with the board `svd_only` flag and the
SVD import remains E5 W4/W5 (`pyqemu/construct.py:prepare` has no DTS
integration yet).

### 3.3 Catalogue shape and provenance (D22, D9)

No DTS or SVD input file is vendored or copied into the QEMU tree
(D22 `.agents/decisions.md:365-373`). The catalogue stores metadata
only; the importer reads only pinned inputs from a local cache outside
the tree, keyed by hash. The catalogue schema (illustrative; no real
entries, URLs or hashes are recorded by U21 because nothing was
fetched):

```yaml
catalogue_version: 1
inputs:
  - id: "stm32f405-svd"            # unique id referenced by SourceRef.catalog_id
    kind: "svd"                    # "dts" | "svd" | "overlay"
    url: "https://<upstream>/<path>@<pinned-commit-or-tag>"
    revision: "<immutable commit or tag>"
    sha256: "<64 lowercase hex>"
    size: <bytes>
    licence: "<SPDX id or per-file licence text>"
    provenance: "<upstream project, repository path, commit>"
    fetched: null                  # set by the U22 fetch/verify step
```

The per-file licence/provenance record required before any exception
(D9 `.agents/decisions.md:224-236`; D22) carries `licence`,
`licence_source`/URL, `copyright`, `provenance` (upstream project, path,
revision) and `reviewed_by`/`reviewed_date`. The U22 fetch step verifies
the hash before the importer sees a file; a mismatch or missing record
is `ProvenanceError`. OC4 resolves the resolve/cache rule: when the SVD
file is not available locally, U22 resolves it from the pinned URL and
verifies the pinned `sha256`; every run with a local SVD verifies its
`sha256` and reuses the pre-processed cache only when the cache records
the same SVD `sha256`, otherwise it rebuilds the cache. The source SVD
and its cache may live in the current project or the per-user state
cache (e.g. `~/.local/state/qemu/...`), never in the QEMU tree
(D22/OC10). Catalogue metadata lives with the pyqemu machine/harness
distribution outside the QEMU tree (OC10).

Firmware inputs (kind `firmware`, a pinned tar archive with
individually pinned `members`, see `pyqemu/catalogue.py`) are cited per
member, never per archive (D22 note, `qemu:U399`): an IR element built
from a member carries
`Provenance("firmware", <entry id>, <location>, catalog_sha256=<member
sha256>)` from `ResolvedMember.provenance(location=None)`, whose default
`location` is the member's path in the archive. `ResolvedInput.provenance`
refuses a `firmware` archive. A member whose cached bytes no longer
match its pin is a `ProvenanceError` when it is read. Licence records
for a firmware archive stay on the catalogue entry (`qemu:U400`).

### 3.4 DTS preprocessing and DTB cache (OC4 extension)

D19 fixed P1 for the DTS importer: `cpp` + `dtc -@` + a Python FDT
reader. Like the SVD path (OC4), DTS is preprocessed/compiled first and
the result is cached; this is a construction-time step and L3 still
consumes only `MachineIR` (D18).

- Preprocess and compile the pinned DTS sources/includes/overlays with
  the user's extra flags, include paths and defines
  (`cpp -I... -D...`), then `dtc -@` to a DTB and read it with the
  Python FDT reader into partial `MachineIR` (D19).
- Hash the pinned DTS sources, includes and overlays; each run verifies
  their `sha256`s and checks the cache. The cache is keyed by the input
  hashes, the preprocessing/compile flags (includes, defines, extra
  user flags) and the `cpp`/`dtc` tool identity/version; any difference
  rebuilds the cache file. A compile or parse failure is a typed
  `DtsCompileError`.
- When DTS sources are not local, resolve them from the pinned catalogue
  URLs and verify the pinned hash first (D22), as for SVD.
- Users may keep the source DTS/includes and the compiled DTB cache in
  the current project (for check-in) or in the per-user state cache
  (e.g. `~/.local/state/qemu/...`), never in the QEMU tree (D22/OC10).

**Implementation status (qemu:U352, E5 W2(b); D63 Option A, D73):** the
compile/hash/cache stage is `pyqemu/catalogue.py` (`InputCache.compile_dtb
-> DtbArtifact`), and the FDT reader plus partial importer is
`pyqemu/dts.py` (`read_fdt`, `import_dtb(DtbArtifact, aliases) ->
DtsImport`).  The compiled DTB is kept as a first-class cached output
(`DtsImport.dtb`) and reused for direct boot; the importer consumes
`DtbArtifact.data`/`provenance()` without re-reading DTS.  The FDT
reader validates bounds, tokens, strings, phandles (0/0xffffffff
rejected), duplicate siblings and nesting depth (cap 64,
`MAX_FDT_DEPTH`); malformed/too-deep input raises `DtsCompileError`.
Its output is partial `MachineIR`: cpus, memory, reserved-memory and
`/memreserve/` (base 4096-aligned, any size since U411; unaligned
reserved entries skipped with a warning), reg/ranges translation
(zero-cell ranges rejected; address-only bus child reg ignored with
`DTS-REG-ADDRESS-ONLY`),
GICv2-family 3-cell SPI/PPI decoding, alias mappers (`IRQMapper` also
declares `IRQOutput`; disabled controllers/clock providers skipped),
clocks, `status`/`secure-status` filtering and `/chosen` -> `BootSpec`
only when the caller passes `boot_kernel` (otherwise `machine.boot`
stays None with `DTS-BOOT-KERNEL-MISSING`).  Error policy: only an
alias `IRQMapper.controller` disagreement is `ImportMismatchError`;
malformed/unsupported mapper expressions and missing properties are
`DtsCompileError`; base/size cross-check stays in `svd.cross_check`
(3.2).  Alias `dts:` property expressions: bare `dts:<prop>` decodes an
empty property as `True` (bool), a single NUL-terminated printable-ASCII
string as `str` before the 4-byte cell (so `"smc"` is a str and
24000000 is a `u32`), else a 4-byte `u32`; explicit `dts:u32:<prop>`,
`dts:str:<prop>` and `dts:bool:<prop>` prefixes disambiguate.  Register maps/blocks, impl without an alias, buses,
views/secure-world placement and non-GIC controllers remain
SVD/alias/L3/W5 work; direct-boot lowering landed in U416 (D69, section
2.1) and the DK2 direct-boot machine variant is D78 (`qemu:U417`).  The
production SVD cross-check expectation builder is
`pyqemu.svd.expectations_from_dts` (3.2,
qemu:U354); it is used by `tests/pyqemu/test_dts.py`, which now has 38
tests (37 pass plus the system-dtc case skipped when dtc/cpp are
absent) and uses a synthetic stdlib DTB writer (meson
`find_program('dtc', required: false)`; no gated subproject added).
Calling `svd.cross_check` from the construct/board path with the board
`svd_only` and controller id remains W4/W5.

**Residuals (qemu:U355, E5 W2(b) follow-up; each names its wave):**

- **GICv2 PPI**: the partial IR encodes PPI as line `1024 + number`
  with the CPU mask preserved in `DecodedInterrupt.cpu_mask`, both
  exposed in `DtsImport.interrupts`; lowering those partial lines to
  QEMU per-CPU GPIO lines is **W5**.
- **`/aliases` node**: not applied.  `/aliases` is a guest path-name
  table (`serial0 = "/soc/..."`), not hardware topology, so the
  importer skips it: it does not assign IR ids (still `/__symbols__`
  labels or sanitized node names) and the compiled `DtsImport.dtb`
  keeps it for direct boot.  Using aliases in boot/DTB fixups, if a
  consumer ever needs them, is **W5**.
- **`bus_address`**: an address-only child `reg` under
  `#size-cells = 0` (I2C/SPI/MDIO) is validated then ignored with
  `DTS-REG-ADDRESS-ONLY`; it is not stored in `DeviceNode.bus_address`.
  The D43 lowering exists in construct, but the partial IR creates no
  bus nodes/bus ids; decoding the address and attaching the device to
  its bus is **W4** (STM32MP1 I2C/SPI bus and device wave).
- **`secure-status` per-view split**: secure-only nodes stay enabled in
  the partial IR with `DTS-SECURE-ONLY`; no per-view split is applied.
  `DeviceNode` has no view field (views are referenced only through
  memory/MMIO `container=` and links) and the NS/S view ids plus
  secure-device placement are board/ETZPC/TZC design (D65 generic views
  landed in W1; STM32MP1 secure placement is **W4**).
- **`_alias_table` duplication**: closed in `qemu:U355`.  The table
  normalization lives in `pyqemu.ir._alias_table`; both
  `pyqemu/dts.py` and `pyqemu/construct.py` call it, so the importer
  keeps no copy and stays stdlib/IR-only and independent of construct.
  `tests/pyqemu/test_ir.py` covers the shared helper;
  `tests/pyqemu/test_dts.py` covers `/aliases` skipped-by-design,
  address-only `bus_address` absence and secure-only no-view behavior
  (`python3 tests/pyqemu/test_dts.py`: 38 tests, 1 skipped;
  `python3 tests/pyqemu/test_ir.py`: 26 tests OK).

## 4. Override precedence and fallback behaviour

### 4.1 Recommended precedence chain

The chain below is the user-resolved contract of 2026-12-19 (section 5).
Highest precedence first
(expanding the adoption-plan chain, `pyqemu-adoption-plan.md:233-239`):

1. **Explicit L3 override** (`Override` in the machine file): can
   replace the node implementation, a register/field/reset/access
   value, hook attachment or wiring. It wins over every lower level.
2. **Aliased device model (QOM type or Python peripheral)**: the
   selected implementation owns its MMIO range, register behaviour,
   IRQ outputs, clock inputs/outputs, reset and migration. Its
   implemented registers win at runtime over SVD metadata; SVD is a
   cross-check unless the model opts into generated tables (OC3).
3. **SVD-backed register block** (`svd_stub`): generated from the SVD
   register map for a node without a higher-priority model or where the
   model defers registers; register access/reset semantics follow SVD;
   stateful (OC1-A) with a generated VMState migration table (OC7-A).
4. **Lower-priority `unimp` fallback overlay**: `create_unimplemented_device`
   at priority `-1000` (`include/hw/misc/unimp.h:58-60,72`), logging
   `LOG_UNIMP` and returning 0/ignoring writes
   (`hw/misc/unimp.c:21-40`). It only sees addresses not covered by a
   higher-priority region (`docs/devel/memory.rst:200-219`).

If no alias, model, SVD block or unimp overlay covers an address, that
is a validation gap: the schema requires an explicit fallback or
warning policy (OC2/OC9), not a silent QEMU unassigned access.

### 4.2 Who wins for each concern

| Concern | Order (highest → lowest) |
|---|---|
| Device implementation | explicit L3 override (`qom`/`python`/`svd_stub`/`unimp`) → alias-table QOM/Python model → SVD-backed stub → `unimp` overlay |
| Register definition (existence, offset, width, fields, reset) | L3 override → (for `svd_stub`) SVD block; for `qom`/`python` the model's own definitions are authoritative; SVD metadata is cross-check only |
| Register runtime behaviour | L3 override replacing the implementation → QOM/Python model implementation → SVD generated semantics (masks/pre/post hooks) → `unimp` (only if the whole address is unmapped) |
| Hook attachment | L3 explicit hook → alias mapper/hook → generated/framework defaults; runtime Python hooks on `impl=="python"` or per-register/field on C/`svd_stub` under OC6-B (D18 exception, no-hook fast path) |
| IRQ wiring | L3 explicit wiring → DTS `interrupts` mapped by the alias table → SVD `<interrupt>` (metadata/cross-check; controller topology needs DTS/alias) → unconnected warning/required-link error |
| Clock wiring | L3 explicit wiring → DTS `clocks`/`clock-names` mapped by the alias table → SVD has no clock tree → unconnected (device realize may fail, e.g. `hw/arm/stm32f405_soc.c:105-113`) |
| Bus attachment | L3 explicit → DTS/alias mapper → unconnected system bus |
| Memory map (base, size, priority) | L3 override → DTS `reg`/alias mapper → SVD `<baseAddress>`/`addressBlock`; DTS↔SVD mismatch is an error, not a pick |
| Reset value | L3 override → device/Python model reset → SVD `resetValue`/`resetMask` (for `svd_stub`) → typed unresolved-reset error (OC5) |
| Firmware | L3/build construction-time declaration; never a D27 machine property; validated before C |

### 4.3 Overrides, merge and mismatch reporting

Overrides are applied in tuple order after alias resolution and before
validation of the construction plan. `replace` substitutes the target;
`merge` changes declared fields only; `delete` removes an existing
target explicitly; `add` requires no existing name. A target that does
not resolve without an explicit `add` is `OverrideError`. A merge must
not change an immutable identity field (`id`, `name`, owning block) —
that is `replace` or `delete`+`add`. Each operation emits a merge-report
entry naming the prior source and the override provenance. DTS/SVD
mismatches that the importer cannot reconcile are `ImportMismatchError`
until an override explicitly selects a source; the schema never treats
"the override is newer" as an implicit tie-break.

### 4.4 Uncovered and unmapped registers (warn, not fault)

D3 signed: "registers not covered by the device model warn rather than
fault" (`.agents/decisions.md:30-35`). Three distinct cases:

1. **Inside an SVD-backed register block**: an offset with no matching
   register goes through the Register API's
   `register_write_memory`/`register_read_memory`, which log
   `LOG_GUEST_ERROR` and ignore the write or return 0
   (`hw/core/register.c:179-233`, warnings at `:195-197,224-226`).
   A POR-only custom `MemoryRegionOps` must reproduce the same
   warn-not-fault contract (OC1).
2. **Address not mapped by any device**: a lower-priority `unimp`
   overlay from `create_unimplemented_device`/`create_unimplemented_devices`
   at priority `-1000` logs `LOG_UNIMP` and returns 0/ignores writes
   (`hw/misc/unimp.c:21-40,100-117`; `include/hw/misc/unimp.h:49-73`).
   This is the pattern STM32F405 uses for its unmodelled peripherals
   (`hw/arm/stm32f405_soc.c:257-298`).
3. **Inside a QOM device's mapped region but ignored by the model**:
   the lower-priority overlay never sees it, because the higher-priority
   region hides the whole address range (a device that maps its whole
   peripheral and ignores a register internally never reaches the
   fallback; `renode-model.md:254-257`). Only the device model can warn
   or leave holes/use the generated table. The schema reports this as a
   pitfall; it cannot fix it from outside.

QEMU Register API constraint: `register_write_val()` asserts `reg->data`
(`hw/core/register.c:23-25`), so a `RegisterAccessInfo` table is
stateful and needs allocated backing storage (`register_init_block32/64`
takes a data array, `include/hw/core/register.h:188-210`).
`register_reset` writes `access->reset` into that data
(`hw/core/register.c:160-177`). A POR-only stateless fallback needs a
custom `MemoryRegionOps` (or no storage), not a null `reg->data`.
OC1-A resolves stateful writes; migration follows OC7-A (a generated or
declared VMState table).

Warning policy is OC2: the existing primitives differ — the Register
API uses `LOG_GUEST_ERROR` for unimplemented registers
(`hw/core/register.c:195-197,224-226`), `unimp` uses `LOG_UNIMP`
(`hw/misc/unimp.c:25,36`), and neither rate-limits. The 2026-12-19
resolution keeps those channels and adds a rate-limited warning sink
that de-duplicates by log format string (not expanded message content),
shows the first and last message of a suppressed group with
suppressed/total counts, and engages only when the rate is too high.
The original format string must survive the error/exception object path
(or be walkable through the original error chain); suppression state is
per-machine/per-device (D1), never a new mutable global.

Settled (`qemu:D42`, U282) and implemented (`qemu:U283`, `qemu:U24`):
`REG-UNMODELLED` stays warning-only. The construct layer surfaces
`RegBlockDescriptor.diagnostics` in `ConstructionPlan.diagnostics` and
`Construction.diagnostics`, and `construct_from_ir` writes each warning
once (stderr by default) without failing the build.
`Machine.add_register_block` itself still returns the device and does
not attach the diagnostics (accepted layering: the plan carries them;
the C block continues to warn on access through the OC2 sink).

### 4.5 Python hooks and the D18 runtime boundary

- Construction-time hooks (alias mappers, override functions, build
  parameter providers) run inside the M1 hook or definition resolution
  and disappear once objects exist. They may call the high-level API
  during `build(m)`; they never run on a guest access.
- Runtime Python hooks are the Python peripheral API itself: a
  `Peripheral` subclass with `REGIONS`, `realize`, `reset`, `read`,
  `write`, `unrealize` (`pyqemu/peripheral.py:248-279`). This is the
  D4/E6 model: callbacks hold BQL+GIL, no QEMU calls, typed
  `PeripheralAccessError` results, no exception across C
  (`pyqemu/peripheral.py:23-56,83-113`; `python-peripheral-api.md:528-654`).
- A node with `impl=="python"` may carry an SVD register map as
  metadata/scaffolding/validation; at runtime its Python methods own
  behaviour, not a C generated table. Per-register/field runtime Python
  hooks on C/`svd_stub` blocks are allowed under the OC6-B D18
  exception; they use the same BQL/GIL/no-exception boundary and must
  leave the no-hook C fast path unchanged. The implementation includes
  a callback-cost measurement.
- Python peripherals expose sysbus IRQ outputs (`IRQ_OUTPUTS`, D44,
  U217); the schema accepts their declared `irq_out` as `kind=="irq"`
  link sources (signed `qemu:D45`, U303; U230 option B superseded).
  They are not migratable in v0
  (`pyqemu/peripheral.py:54-56`).

### 4.6 Interface points with D5/D6 and D1

- **D5 emulated time/RTC**: `ClockNode` is QEMU's qdev clock tree
  (frequency, source, mul/div; `hw/core/clock.c:66-73,144-155`;
  `pyqemu/board.py:612-618`), not the virtual clock/icount/RTC. The
  RTC policy (`pyqemu/board.py:72-80`) and synchronization hook
  (`virtual-clock-hook.md`, U45/U47) are separate. The schema has no
  time-base, RTC or skew field.
- **D6 interconnect**: `PortDecl`/`ports` carries only a named typed
  endpoint; D6 owns the wire protocol and port taxonomy
  (`interconnect-protocol.md`). No link, transport or timing data is in
  the IR; L4/E8 binds endpoints.
- **D1 isolation**: `MachineIR`, alias tables and catalogue metadata are
  immutable/read-only values; per-machine construction state is owned
  by the `_Construction`/machine object; runtime state is QOM device
  state or Python peripheral instance state. No IR cache keyed by
  machine and no mutable module global is introduced.

## 5. Resolved choices (user sign-off 2026-12-19)

The user reviewed this note and resolved every open choice on
2026-12-19. The resolutions below are the normative contract for
U22-U25; the alternatives remain as rationale. Store nodes and D-ids
for follow-on work are recorded in the tracker.

### OC1 — Fallback register statefulness (resolved 2026-12-19)

- **A. Stateful writes** (stored in allocated backing storage, reset via
  `register_reset`, explicit migration rule). Matches the QEMU Register
  API's `reg->data` model (`hw/core/register.c:23-25,160-177`) and the
  user intent that SVD is a preprocessing source for register maps, not
  a reset-value-only stateless fallback (`renode-model.md:244-261`).
- **B. POR-only stateless fallback** (read returns reset value, write
  logs, no storage; needs a custom `MemoryRegionOps`). Smaller, no
  migration, but a guest that writes then reads back sees reset values.
- **Resolution: A.** Stateful writes with allocated backing storage and
  reset via `register_reset`; migration follows OC7-A (a generated or
  declared VMState table). B remains available only for explicit "SVD
  metadata only" stubs.

### OC2 — Warning channel and rate (resolved 2026-12-19)

- **Channel:** `LOG_GUEST_ERROR` for an unknown register inside an
  SVD-backed block (matches the Register API,
  `hw/core/register.c:195-197,224-226`); `LOG_UNIMP` for a whole `unimp`
  device (`hw/misc/unimp.c:25,36`).
- **Resolution:** keep those channels and add a **rate-limited warning
  sink** with suppression and total counts. Events are de-duplicated by
  their **log format string**, not by expanded message content or
  address: accesses to many different unmapped addresses that produce
  the same log-event format collapse into one suppressed group. When a
  format string's rate is too high, the sink shows the **first and the
  last message** of that group plus the suppressed and total counts.
  The walk/suppression machinery engages only when the rate is too high;
  below the threshold the normal logging path is unchanged. The original
  format string must survive the error/exception object path (or be
  walkable through the original error chain) so the sink can group by
  format string rather than reconstructed text; formatting arguments are
  rendered for the first and last emitted messages. Suppression state is
  per-machine/per-device (D1), never a new mutable global.
  Implementation is owed by U22/U24 and tracked as store debt; the
  `svd_stub` register block's sink is delivered by U259 (section 7,
  "U259 rate-limited warning sink", with the threshold policy).

### OC3 — Precedence where device model and SVD/override disagree (resolved 2026-12-19)

- **A. QOM/Python model wins** for registers it implements; SVD is
  cross-check metadata and differences are reported (warning/error).
- **B. SVD default wins** for reset/access where the model has no
  explicit value; model behaviour wins only where coded.
- **C. Alias entry declares per-register deferral** (`defer_to_svd`)
  explicitly; otherwise A.
- **Resolution: A with explicit per-node opt-in**; C (per-register
  deferral) is deferred to a later extension. A QOM device's C methods
  own runtime MMIO; a lower-priority overlay cannot intercept inside its
  region (`renode-model.md:254-257`). An override must select `svd_stub`
  (or a hook) to change behaviour, and the merge report names the
  disagreement. Hidden partial merges of C behaviour and SVD values are
  rejected.

### OC4 — Build-time generated register tables vs construction-time preprocessing (resolved 2026-12-19)

- **A. Build-time generated C tables** (`RegisterAccessInfo` arrays
  compiled into the fork, like pxdgen's generated outputs). Fast
  startup, no SVD parse per run; requires a per-board/SVD build step and
  Meson integration, and cannot cover an arbitrary runtime-defined board.
- **B. Construction-time preprocessing** (Python reads the pinned SVD and
  builds a compact descriptor consumed by a generic C register-block
  device; overrides applied before C; runtime MMIO is C). No per-board
  compile; supports L3 overrides and hand-written IR; one-time
  construction cost; keeps D18's construction-time boundary.
- **C. Runtime SVD parsing/stateless ApplySVD** — rejected by D3/D18
  and the user intent (`renode-model.md:244-261`).
- **Resolution: B, extended with SVD resolve/hash/cache handling (and
  the same for DTS/DTB, section 3.4):**
  - When a machine first runs the SVD cache may not exist yet, and the
    SVD file may not be available locally. Resolve it from the pinned
    catalogue URL (Renode-style fetch for a specific SoC), then verify
    its pinned `sha256` (D22) before use.
  - Each run with a local SVD verifies its `sha256sum`, then checks the
    pre-processed cache, which records the SVD `sha256` it was built
    from. A matching cache is reused; a cache from a different SVD
    `sha256` is rebuilt.
  - The same resolve/hash/cache rule applies to DTS/DTB: preprocess
    with the user's extra flags/includes/defines, compile with
    `dtc -@`, then cache keyed by input hashes, flags and tool
    version, rebuilding on any difference (section 3.4).
  - Users may keep the source inputs and their caches in the current
    project (for check-in) or in a per-user state cache (e.g.
    `~/.local/state/qemu/...`). Neither location is the QEMU tree
    (D22/OC10).
  - No SVD is parsed at runtime; the generic C register-block device and
    descriptor format were delivered by `qemu:U257` (section 7). A
    build-time generated table (A) remains an optional cache artifact
    later for a fixed board.

### OC5 — SVD dialect scope, validation strictness and missing resets (resolved 2026-12-19)

- **Resolution:** accept the common CMSIS-SVD 1.3 subset listed in
  section 3.1; structural/semantic errors are typed errors
  (`SvdSchemaError`/`UnsupportedSvdFeature`), optional metadata and
  name-only drift are warnings; missing `resetValue`/`resetMask` is a
  typed error resolved by an explicit override (never silent zero);
  `.svd.gz` is unsupported in v0 unless the fixtures require it. U25
  builds fixture coverage for each gap.

Real-file rules resolved 2026-12-19: see 3.1.1.

### OC6 — Runtime per-register Python hooks vs D18 (resolved 2026-12-19)

- **A. Python peripheral only**: runtime Python lives in a `Peripheral`
  subclass (`impl=="python"`).
- **B. Per-register/field Python hooks** on generated C blocks: puts
  Python on a runtime MMIO path outside E6 and requires a D18 exception
  plus a callback-cost measurement.
- **Resolution: B.** Supported on C/`svd_stub` register blocks as an
  explicit D18 exception for per-register/field Python hooks. The user
  accepted the extra work and the small risk, with the constraint that
  the C fast path must not regress when no hook is registered. Hooks use
  the same BQL/GIL/no-exception boundary as `pyqemu/peripheral.py`
  (`pyqemu/peripheral.py:23-56,83-113`). The implementing work includes
  a callback-cost measurement.
- **Migration of the hooks' state: signed `qemu:D41` option C,
  delivered by `qemu:U280`** (2026-12-21). A hook declares the state
  that migrates with its block (`pyqemu.regblock.migrate_state`); the
  rule is in section 2.5 ("Hook-state migration") and section 7 ("U280
  D41 C hook-state migration").

### OC7 — Reset and migration semantics for generated stateful blocks (resolved 2026-12-19)

- **A. Generate/declare a VMState table** so fallback register state
  migrates with the machine.
- **B. v0 unmigratable** (`VMStateDescription.unmigratable = 1`, as the
  Python peripheral shim does for Python state,
  `python-peripheral-api.md:469-477`; `pyqemu/peripheral.py:54-56`), so
  savevm/migration fails loudly rather than silently losing state.
- **Resolution: A.** Generate or declare a VMState table for the
  generated stateful blocks so their state migrates; reset remains
  always implemented (`register_reset`, `hw/core/register.c:160-177`).
  The earlier recommendation (B) is superseded.
- **Delivered: `qemu:U261`** (2026-12-20). The `pyqemu-regblock`
  vmsd migrates the register storage behind a descriptor fingerprint
  check (section 7, "U261 VMState table"); no `svd_stub` block is
  unmigratable any more. The Python peripheral shim stays unmigratable
  (U227).
- **Hooked blocks: `qemu:D41` option C, delivered by `qemu:U280`**
  (2026-12-21). The settled rule: a hooked block migrates its register
  storage (U261) and, in the subsection `pyqemu-regblock/hook-state`
  after it, the state its hooks declare (section 2.5, "Hook-state
  migration"); a block with a declaration has the declaration in its
  fingerprint, a block without one keeps the U261 fingerprint and
  stream. Undeclared hook state is fresh on the destination, as after a
  reset; capture and restore failures fail the migration cleanly.

### OC8 — Override merge/delete semantics and mismatch source selection (resolved 2026-12-19)

- **Resolution (as recommended):** tuple order, last-wins, with
  `replace`/`merge`/`delete`/`add` as in 2.5; `merge` accepts only an
  explicit allowlist (`props`, `mmio`, `clock_in`, `irq` wiring,
  register/field access/reset/fields) and rejects identity changes;
  `delete` requires an existing target; source-selection overrides for
  DTS/SVD mismatches must name the source explicitly
  (`source="dts"|"svd"|"alias"|"override"`). Record every operation in
  the merge report.
- **Amended by `qemu:D40` option B (signed 2026-12-20, implemented by
  `qemu:U279`; section 2.5):** `SourceSelection`/`SourceMismatch` are
  `pyqemu.ir` value types (re-exported unchanged by
  `pyqemu.overrides`); `delete` also takes a hook path (`DEVICE#HOOK_ID`,
  `#HOOK_ID`), and deleting a device, register or field cascades to the
  hooks that target it or lie inside it, one merge-report entry per
  hook with `cascade` naming the deleted path, while IRQ/clock/bus
  links and memory mappings do not cascade; a register access or action
  with no Register API mask is a per-register/field `REG-UNMODELLED`
  diagnostic that leaves the register unmodelled (answered as uncovered)
  and the rest of the block usable, not a whole-block
  `RegisterSchemaError`. Overlaps stay `RegisterConflictError`.
- **Amended by `qemu:D38` option B (signed 2026-12-20, implemented by
  `qemu:U278`; section 2.5):** the override targets extend to machine
  `memory`, `buses`, `clocks`, `controllers` and `irq_links` as
  `SECTION.ID` (anonymous IRQ links unaddressable; a target with two
  readings is ambiguous) and to a device's `clock_out`, `bus` and
  `bus_address` as device merge keys. Per-kind merge allowlists: memory
  `base`/`size`/`priority`/`container`/`alias_of`/`alias_offset`/
  `read_only`; clock `hz`/`source`/`period_mul`/`period_div`; bus
  `provider`/`local_name`; controller `device`/`num_lines`/
  `line_names`; IRQ link `source`/`target`; `id` is identity. The OC8
  device/register/field allowlist and its errors are unchanged. Bad
  values of the new targets are `SchemaError` when applied; their
  references are resolved after the last override
  (`UnknownReferenceError`; container kind and cycles `SchemaError`).

### OC9 — Unknown compatible/alias fallback policy (resolved 2026-12-19)

- **Resolution (as recommended):** an explicit alias-table entry or
  explicit L3 override is required for a node that must be modelled; an
  unmatched compatible becomes `unimp` with a diagnostic only when the
  board definition opts into `allow_fallback=True` (default false in
  strict validation), and an SVD-only peripheral is created only with an
  explicit `svd_only` import/source flag. No silent device creation;
  tests can assert the diagnostic. Record the policy in the alias
  table/definition schema.

### OC10 — Catalogue storage, cache location and licence review gate (resolved 2026-12-19)

- **Resolution (as recommended):** catalogue metadata lives with the
  pyqemu machine/harness distribution outside the QEMU tree; input bytes
  live in a hash-keyed local cache outside the tree (project-local or
  per-user state cache per OC4); the importer refuses any input without a
  verified `sha256` and a per-file licence/provenance record (D22/D9).
  U21 does not fetch or vendor inputs; U22 fills and verifies entries.

### OC11 — IR ownership and per-machine state details (resolved 2026-12-19)

- **Resolution (as recommended):** immutable frozen IR handed to
  construction; any working copy is owned by the construction object and
  never mutated after validation; alias/catalogue tables are read-only
  data (no per-machine mutation), and per-machine state lives only in
  QOM objects/Python peripherals. Any warning-rate or cache state is per
  construction/machine, satisfying D1; no new mutable global is added.

### 5.1 Smallest contract that unblocks U22-U25

Freeze the IR value types and names in section 2, the alias/override
shapes and the validation error taxonomy; accept the SVD mapping and
strict common-subset rules in section 3 with catalogue metadata and the
OC4 SVD and DTS/DTB resolve/hash/cache stage; adopt the precedence chain (override →
QOM/Python model → `svd_stub` → `unimp`), stateful `svd_stub` storage
with reset and a generated VMState migration table (OC1-A, OC7-A),
warn-not-fault on uncovered registers through the channel policy with a
format-string-keyed rate-limited sink (OC2), construction-time SVD
preprocessing into a generic C register-block device, construction-time
hooks, Python-peripheral runtime hooks, and per-register/field runtime
Python hooks allowed under the D18 exception with a callback-cost
measurement (OC6-B). That contract is enough for U22 to
parse/generate/verify registers and manage the cache, U23 to apply
overrides/hooks, U24 to build the 1P SoC from IR and compare with the C
board, and U25 to build fixtures; all other listed alternatives are
extensions.

## 6. Worked examples

Both examples are illustrative schema uses, not importable code and not
run (`U22`/`U23`/`U24` implement the real path after user review). Values
marked "illustrative" are to be verified by U22 against the pinned SVD.

### 6.1 Example A — STM32F405 / Netduino Plus 2 (existing C board oracle)

The existing board is the oracle: `netduinoplus2` creates a `SYSCLK` of
168 MHz, instantiates the `stm32f405-soc` container and connects its
`sysclk` input (`hw/arm/netduinoplus2.c:34-49`). The SoC container owns
the memory map, clocks, devices, IRQs and unmodelled stubs
(`hw/arm/stm32f405_soc.c:56-322`; `include/hw/arm/stm32f405_soc.h:38-51`).

Anchor facts verified in the worktree:

| Fact | Evidence |
|---|---|
| SYSCLK 168 MHz | `hw/arm/netduinoplus2.c:34-35,43-44` |
| Flash 1 MiB at `0x08000000`, alias at `0x0`; SRAM 128 KiB at `0x20000000`; CCM 64 KiB at `0x10000000` | `include/hw/arm/stm32f405_soc.h:46-51`; `hw/arm/stm32f405_soc.c:124-151` |
| NVIC has 96 lines, 4 priority bits, CPU `cortex-m4`, bitband enabled | `hw/arm/stm32f405_soc.c:153-164` |
| `refclk` is `sysclk` with period multiplier 8, divider 1 (168/8 = 21 MHz) | `hw/arm/stm32f405_soc.c:120-122`; `include/hw/core/clock.h:347-371` |
| RCC `0x40023800`, SYSCFG `0x40013800` IRQ 71, USART2 `0x40004400` IRQ 38, TIM2 `0x40000000` IRQ 28, SPI1 `0x40013000` IRQ 35, EXTI `0x40013C00`, ADC `0x40012000` ORed to IRQ 18 | `hw/arm/stm32f405_soc.c:33-53,166-255` |
| I2C1 `0x40005400` size `0x400` and GPIOA `0x40020000` size `0x400` are currently `create_unimplemented_device` stubs | `hw/arm/stm32f405_soc.c:267,280` |
| Unimplemented-device fallback is priority `-1000` and logs `LOG_UNIMP` | `include/hw/misc/unimp.h:49-73`; `hw/misc/unimp.c:21-40` |

Inputs (catalogue entries to be pinned by U22; no input was fetched):
`stm32f405-zephyr-dtsi` (or the Linux DTS; one DTS source per SoC, R2),
`netduinoplus2-board-dts`, `stm32f405-svd`. DTS supplies topology
(clocks, interrupts, memory); SVD supplies register blocks and
base/IRQ cross-checks.

Alias table (illustrative; the whole-container option and the
per-peripheral option are both shown — U24's IR-built oracle uses the
per-peripheral path, while a board that treats the SoC as one node uses
the container alias):

```python
STM32F405_ALIASES = {
    "st,stm32f405": AliasEntry(
        compatible="st,stm32f405", impl="qom",
        qom_type="stm32f405-soc",
        clocks=(ClockMapper(input="sysclk", source_from="dts:clocks"),),
    ),
    "arm,armv7m": AliasEntry(
        compatible="arm,armv7m", impl="qom", qom_type="armv7m",
    ),
    "st,stm32f2xx-usart": AliasEntry(
        compatible="st,stm32f2xx-usart", impl="qom",
        qom_type="stm32f2xx-usart",
        mmio=(MMIOMapper(region=0),),
        irq=(IRQMapper(output=0, controller="soc.armv7m",
                       target_line_from="dts:interrupts"),),
    ),
    "st,stm32f2xx-timer": AliasEntry(
        compatible="st,stm32f2xx-timer", impl="qom",
        qom_type="stm32f2xx-timer",
        mmio=(MMIOMapper(region=0),),
        props={"clock-frequency": PropExpr(1_000_000_000)},
        irq=(IRQMapper(output=0, controller="soc.armv7m",
                       target_line_from="dts:interrupts"),),
    ),
    "st,stm32f4xx-i2c": AliasEntry(
        compatible="st,stm32f4xx-i2c", impl="svd_stub",
        mmio=(MMIOMapper(region=0),),
    ),
    "st,stm32f4xx-gpio": AliasEntry(
        compatible="st,stm32f4xx-gpio", impl="unimp",
    ),
}
```

IR fragment after DTS+SVD import, alias resolution and the L3 Python
overrides (`overrides=` below; register values inside `I2C1` are
illustrative; the C board leaves it unimplemented, so the SVD stub
replaces the unimp stub):

```python
IR = MachineIR(
    name="netduinoplus2-ir",
    target="arm",
    compatible=("netduinoplus2",),
    sources=(
        SourceRef("stm32f405-zephyr-dtsi", "dts"),
        SourceRef("netduinoplus2-board-dts", "dts"),
        SourceRef("stm32f405-svd", "svd"),
    ),
    memory=(
        MemoryNode("flash", "rom", 0x0800_0000, 1 << 20),
        MemoryNode("flash_alias", "alias", 0x0, 1 << 20,
                   alias_of="flash"),
        MemoryNode("sram", "ram", 0x2000_0000, 128 << 10),
        MemoryNode("ccm", "ram", 0x1000_0000, 64 << 10),
    ),
    clocks=(
        ClockNode("sysclk", "source", hz=168_000_000),
        ClockNode("refclk", "derived", source="sysclk",
                  period_mul=8, period_div=1),
    ),
    controllers=(
        InterruptController("nvic", "soc.armv7m", num_lines=96),
    ),
    devices=(
        DeviceNode(
            "soc.armv7m", role="device", qom_type="armv7m", impl="qom",
            props={"num-irq": 96, "num-prio-bits": 4,
                   "cpu-type": "cortex-m4", "enable-bitband": True},
            clock_in={"cpuclk": ClockRef(clock="sysclk"),
                      "refclk": ClockRef(clock="refclk")},
        ),
        DeviceNode("usart2", qom_type="stm32f2xx-usart", impl="qom",
                   compatible=("st,stm32f2xx-usart",),
                   props={"chardev": "serial1"},
                   mmio=(MMIOMapping(0, 0x4000_4400, 0x400),),
                   irq_out=(IRQOutput("irq", 0),)),
        DeviceNode("timer2", qom_type="stm32f2xx-timer", impl="qom",
                   compatible=("st,stm32f2xx-timer",),
                   props={"clock-frequency": 1_000_000_000},
                   mmio=(MMIOMapping(0, 0x4000_0000, 0x400),),
                   irq_out=(IRQOutput("irq", 0),)),
        DeviceNode(
            "i2c1", compatible=("st,stm32f4xx-i2c",), impl="svd_stub",
            mmio=(MMIOMapping(0, 0x4000_5400, 0x400),),
            registers=RegisterBlock(
                id="i2c1-block", peripheral="i2c1",
                endian="little", width=32,
                address_blocks=(AddressBlock(0x4000_5400, 0x400),),
                registers=(
                    Register(
                        "CR1", 0x00, 32, Access.RW,
                        reset=0x0000, reset_mask=0xFFFF_FFFF,
                        fields=(Field("PE", 0, 1, Access.RW),),
                    ),
                    Register("CR2", 0x04, 32, Access.RW,
                             reset=0x0000, reset_mask=0xFFFF_FFFF),
                    Register("SR1", 0x14, 32, Access.RO,
                             reset=0x0000, reset_mask=0xFFFF_FFFF),
                ),
            ),
        ),
        DeviceNode("gpioa", compatible=("st,stm32f4xx-gpio",),
                   impl="unimp",
                   mmio=(MMIOMapping(0, 0x4002_0000, 0x400,
                                     priority=-1000),)),
        # rcc, syscfg, spi1, exti, adc + or_irq omitted: same shape
    ),
    irq_links=(
        IRQLink("usart2_irq", IRQRef("usart2", 0),
                IRQRef("soc.armv7m", 38)),
        IRQLink("timer2_irq", IRQRef("timer2", 0),
                IRQRef("soc.armv7m", 28)),
    ),
    overrides=(
        Override(
            target="usart2", op="merge",
            value={"props": {"chardev": "serial1"}},
            reason="board console", provenance=Provenance(
                "override", "board-dts", "board overlay"),
        ),
        Override(
            target="i2c1.CR1", op="merge",
            value={"reset": 0x0000, "reset_mask": 0xFFFF_FFFF},
            reason="illustrative L3 register override; wins over SVD",
            provenance=Provenance("override", "board", "overrides.py"),
        ),
    ),
)
```

Register access and reset walkthrough:

1. **Reset**: the SVD stub's backing storage is reset with
   `register_reset` (`hw/core/register.c:160-177`); `I2C1.CR1` reads
   `0x0000`. The L3 `CR1` override is applied before C and wins over the
   SVD `resetValue`; `register_write_val` requires the allocated backing
   array (`hw/core/register.c:23-25`; `include/hw/core/register.h:188-210`).
2. **Write/read**: a guest write to `I2C1` offset `0x00` finds `CR1` by
   address, applies the `ro`/`w1c`/`rsvd`/write-enable mask and stores it
   (`hw/core/register.c:187-204`). Under OC1-A (stateful) a read returns
   the stored value, and the generated VMState table (OC7-A) migrates
   it.
3. **Read-only**: a write to `SR1` (`Access.RO`) is masked by the `ro`
   mask (`hw/core/register.c:103-108,119`) and does not change state.
4. **Uncovered register**: an access to `I2C1` offset `0x40` (not in the
   block) takes the Register API's unknown-register path, logs
   `LOG_GUEST_ERROR` and returns 0 / ignores the write
   (`hw/core/register.c:194-198,223-227`) — warn, not fault (D3).
5. **QOM model vs SVD**: `usart2` is a C QOM model; its own register
   behaviour wins at runtime (OC3-A). The SVD block for USART2 is
   cross-checked; if DTS places it at `0x40004500` while SVD says
   `0x40004400`, `ImportMismatchError` is raised and an explicit source
   override is required. For `I2C1`, the C board's `unimp` stub
   (`hw/arm/stm32f405_soc.c:267`) is replaced by `svd_stub` at priority `0`;
   the old unimp mapping at `-1000` would only cover addresses outside
   the higher-priority region.
6. **Clock wiring**: `sysclk` connects to `soc.armv7m.cpuclk`; `refclk`
   is derived with `period_mul=8, period_div=1` and connects to
   `soc.armv7m.refclk` (`hw/arm/stm32f405_soc.c:120-122,158-159`). This is the
   qdev clock tree, not D5 emulated time.
7. **Unmodelled board nodes**: `gpioa` remains an `unimp` device at
   priority `-1000`; accesses log `LOG_UNIMP` and return 0
   (`hw/misc/unimp.c:21-40`; `include/hw/misc/unimp.h:58-60,72`). The
   `unimplemented-device` construction must go through the error-returning
   high-level `Device` wrapper, not the inline `create_unimplemented_device`
   helper whose `sysbus_realize_and_unref` uses `error_fatal`
   (`include/hw/misc/unimp.h:66-72`; D11).

The alternative whole-container alias maps `st,stm32f405` to
`stm32f405-soc` and uses the C container's internal map (matching
`hw/arm/stm32f405_soc.c:124-298`); its memory map is compared with the
IR for U24's equality check. The existing C container also shows why the
IR needs explicit `MemoryNode`/`RegisterBlock` construction helpers:
the high-level API had `add_ram` only until U256 added `add_rom`,
`add_alias` and `add_container` (finding below).

### 6.2 Example B — Python peripheral, construction hook, SVD stub and warning

A minimal board: a `Counter` Python peripheral, a construction-time
hook selecting its start value, an SVD-backed `wdt` stub with an
uncovered register warning, and an `unimp` fallback for an unmapped
range.

```python
IR = MachineIR(
    name="demo-board",
    target="arm",
    memory=(
        MemoryNode("ram", "ram", 0x2000_0000, 64 << 10),
        # MemoryNode.container (U269): a scratch RAM at offset 0x1000 in
        # the "ext" container, so at guest 0x6000_1000
        MemoryNode("ext", "container", 0x6000_0000, 64 << 10),
        MemoryNode("scratch", "ram", 0x1000, 4 << 10, container="ext"),
    ),
    devices=(
        DeviceNode(
            "counter0", impl="python",
            python=PythonImpl("boards.counter:Counter", {"start": 0}),
            mmio=(MMIOMapping(0, 0x4000_1000, 0x10),),
            hooks=(
                Hook("counter_start", "construct", "counter0",
                     "boards.demo:pick_start", "merge",
                     {"default": 7}),
                Hook("counter_write", "runtime", "counter0",
                     "boards.counter:Counter.write", "replace"),
            ),
        ),
        DeviceNode(
            "wdt", impl="svd_stub",
            mmio=(MMIOMapping(0, 0x4000_2000, 0x100),),
            registers=RegisterBlock(
                id="wdt-block", peripheral="wdt",
                endian="little", width=32,
                address_blocks=(AddressBlock(0x4000_2000, 0x100),),
                registers=(
                    Register("CTRL", 0x00, 32, Access.RW,
                             reset=0x0000, reset_mask=0xFFFF_FFFF),
                    Register("LOCK", 0x04, 32, Access.WO,
                             reset=0x0000, reset_mask=0xFFFF_FFFF),
                    Register("STATUS", 0x08, 32, Access.RO,
                             reset=0x0000, reset_mask=0xFFFF_FFFF),
                ),
            ),
        ),
        DeviceNode(
            "misc", impl="unimp",
            mmio=(MMIOMapping(0, 0x4000_3000, 0x1000, priority=-1000),),
        ),
    ),
)
```

Illustrative Python peripheral (uses the U27/U28 API; see
`pyqemu/peripheral.py:248-279` and `python-peripheral-api.md:734-812`):

```python
class Counter(Peripheral):
    REGIONS = (MMIORegion(name="regs", size=0x10,
                          valid=AccessSize(1, 4),
                          impl=AccessSize(1, 4)),)

    def __init__(self, start: int = 0):
        self.value = start & 0xFFFF_FFFF

    def realize(self) -> None:
        self.value &= 0xFFFF_FFFF

    def reset(self, kind: ResetType) -> None:
        self.value = 0

    def read(self, region, offset, size, attrs) -> int:
        if offset == 0:
            return self.value
        raise PeripheralDecodeError(f"no register at {offset:#x}")

    def write(self, region, offset, value, size, attrs) -> None:
        if offset == 0:
            self.value = value
        else:
            raise PeripheralDecodeError(f"no register at {offset:#x}")

    def unrealize(self) -> None:
        pass
```

Behaviour and validation:

- **Construction**: the `construct` hook `boards.demo:pick_start` runs
  inside the M1 hook/definition resolution, merges `start=7`, and
  constructs `counter0` through `Machine.add_peripheral`
  (`pyqemu/board.py:1547-1609`). The class's `REGIONS` is cross-checked
  with `DeviceNode.mmio` (name/size/region count); mismatch is
  `SchemaError`. `Counter` overrides `reset`, as required
  (`pyqemu/peripheral.py:291-292`); realize is rollback-safe; unrealize
  is called once by `Device.destroy`/`Machine.close`
  (`python-peripheral-api.md:489-526`).
- **Runtime behavioural hook**: `Counter.read`/`write`/`reset` are the
  runtime hook; the `Hook` row names the method explicitly. They run
  with BQL+GIL, may touch only `self.value`, and never call QEMU
  (`pyqemu/peripheral.py:23-33`). A read at offset `0x00` returns
  `7` after realize; a write stores `0x2A` and a read returns `0x2A`;
  `reset(COLD)` restores `0`; an access at offset `0x04` raises
  `PeripheralDecodeError`, converted to `MEMTX_DECODE_ERROR`
  (`pyqemu/peripheral.py:104-108`). `counter0` declares no `irq_out`:
  its class has no `IRQ_OUTPUTS`, so a declared line is `SchemaError`
  (`qemu:D45`; a class with `IRQ_OUTPUTS` may declare and wire them).
- **SVD-backed stub**: after reset `wdt.CTRL` reads `0x0000`; a write to
  `LOCK` is stored (OC1-A) and migrated by the generated VMState table
  (OC7-A); a write to `STATUS` is masked by `Access.RO`. An access at offset `0x40` (not in
  the block) logs `LOG_GUEST_ERROR` and returns 0 / ignores the write
  (`hw/core/register.c:194-198,223-227`) — the required uncovered
  register warning, not a fault.
- **Unmapped range**: `misc` maps `0x4000_3000..0x4000_3FFF` through the
  `unimp` device at priority `-1000`; accesses log `LOG_UNIMP` and
  return 0 (`hw/misc/unimp.c:21-40`). If the board later adds a real
  device at `0x4000_3000` at priority `0`, the higher-priority region
  hides the overlay there (`docs/devel/memory.rst:200-219`).
- **Rejected shapes** (typed errors): a runtime hook on an `unimp` node
  is `UnsupportedHookError`; a Python peripheral's `irq_out` line at or
  above its class's `IRQ_OUTPUTS`, or a `gpio`-kind link from it, is
  `SchemaError` (`qemu:D45`); a missing `resetMask`/`reset` is
  `RegisterSchemaError` under the strict policy (OC5); duplicate
  register names or overlapping ranges are `RegisterConflictError`; an
  alias with no matching `compatible` is `AliasLookupError` unless OC9
  explicitly allows fallback. Per-register/field runtime hooks on
  C/`svd_stub` blocks are allowed under OC6-B with a callback-cost
  measurement.

## 7. Verification state

### U21 schema review state

Checked in the U21 review worktree (branch `qemu/u21`; original base
`06e4f07c8f`, OC1-OC11 resolution edits on `490c3c3b86`):

- User review and OC1-OC11 resolution: 2026-12-19 (section 5).
- U262 follow-up: `FirmwareImage` (2.1) and `IRQOutput`/`IRQInput` (2.3)
  declarations added to match `pyqemu/ir.py`;
  `git diff --check` passed.
- Every `path:line` citation and every relative markdown link in this
  note resolves to an existing file and an in-range line range: a
  scripted scan found 16 relative links, 108 full `path:line` citations
  (35 shorthand `:line` follow-ups) and 0 errors; the diff passed
  `git diff --cached --check`.
- All QEMU source paths were read from this worktree's layout, including
  `include/hw/core/register.h`, `hw/core/register.c`, `hw/misc/unimp.c`,
  `include/hw/misc/unimp.h`, `hw/arm/stm32f405_soc.c`,
  `hw/arm/stm32f405_soc.h`, `hw/arm/netduinoplus2.c`,
  `include/hw/core/boards.h`, `hw/core/machine.c`,
  `include/hw/core/clock.h`, `hw/core/clock.c`,
  `include/hw/core/sysbus.h`, `include/hw/core/qdev-clock.h` and the
  local `pyqemu/board.py`/`pyqemu/peripheral.py`.
- At the U21 review, no input DTS or SVD file had been fetched or
  parsed; no `dtc`, `pylibfdt` or SVD library was used; catalogue hashes
  and licences were placeholders only. That was true for the U21 review:
  since U22/U260, the STM32F405 SVD is pinned as metadata (no bytes
  vendored) and fetched only into temporary caches; DTS inputs are still
  unpinned.
- No code was written in U21, no QEMU build or test was run, no
  `checkpatch.pl` run (documentation-only change), and no Renode/QEMU
  machine was run.
- The two worked examples are declarative illustrations; their register
  values marked illustrative were not checked against a pinned SVD.

### U22/U260/U262 implementation (2026-12-19)

- U262 `c6868cf0af`: `pyqemu/ir.py` frozen IR value types and flat
  `IRError` taxonomy; the `FrozenValue` helper was added in
  `adf9caf5b2`; `tests/pyqemu/test_ir.py`; standalone run 21 tests OK.
- U22 `adf9caf5b2`: `pyqemu/svd.py` strict CMSIS-SVD 1.3
  importer/normalizer with cross-check and `pyqemu.ir` output; frozen
  fixtures `tests/pyqemu/data/svd/{rich,missing_reset,malformed}.svd`;
  `tests/pyqemu/test_svd.py`. Synthetic run 66 tests OK (6 real-SVD
  cases skipped); real STM32F405 run with `PYQEMU_STM32F405_SVD` 66 OK,
  pinned `sha256`
  `261c70ebbeb17bc982abc7d3c8e257b78e5a89457ddf2d9655bf2f2502f95134`
  matched, 91 peripherals, diagnostics 118 `SVD-ACCESS-FROM-FIELDS`, 23
  `SVD-ALTERNATE-REGISTER`, 2 `SVD-INTERRUPTS-NOT-INHERITED`, 2
  `SVD-DUPLICATE-INTERRUPT`.
- U260 `2db7c2e978`: `pyqemu/catalogue.py`,
  `pyqemu/machines/catalogue.toml` (metadata-only STM32F405 entry, no
  vendored bytes) and `tests/pyqemu/test_catalogue.py`; offline run 30
  tests OK (1 online test skipped); online run with
  `PYQEMU_ONLINE_TEST=1` fetched the SVD into a temporary cache with
  matching `sha256` and size 2164865.
- Meson wiring verified in a fresh configure tree
  `/tmp/opencode/qemu-cfg` (arm-softmmu, docs/tools/guest-agent
  disabled): `./run meson test --no-rebuild pyqemu-ir pyqemu-svd
  pyqemu-catalogue` -> 3/3 OK.
- Checkpatch on each patch: 0 errors, 1 warning (no `pyqemu/` entry in
  `MAINTAINERS`).
- Still unverified / out of scope: real `dtc -@` run (system `dtc`
  absent; a stub `dtc` is used in the U260 tests; QEMU's `dtc` subproject
  is present but was not built); the C-side `svd_stub` register block,
  VMState table and rate-limited warning sink (U257/U259/U261); no QEMU
  extension build for E5 code; no real DTS import (the catalogue has no
  DTS entries yet).

### U23 implementation (2026-12-19)

- Commit `d926372970` `pyqemu: add U23 machine overrides, hook validation
  and register dispatch`: `pyqemu/overrides.py` (1346 lines),
  `tests/pyqemu/test_overrides.py` (1067 lines, 50 tests) and
  `tests/pyqemu/meson.build:358-361` (`pyqemu-overrides`, suite
  `pyqemu`, timeout 60); 3 files changed, 2423 insertions.
- User-approved option A scope: pure-Python override application and
  merge report, hook validation, and Python-level register dispatch. The
  C `svd_stub` per-register/field hook path, its no-hook C fast path and
  the callback-cost measurement are deferred to store debt `qemu:U266`
  after `qemu:U257` (delivered: subsection "U266 per-register/field
  hooks" below).
- `apply_overrides` (`pyqemu/overrides.py:817-862`): targets `node`,
  `node.REG`, `node.registers.REG`, `node.REG.FIELD` and
  `node.registers.REG.FIELD` (`pyqemu/overrides.py:32-39`,
  `pyqemu/overrides.py:381-417`); `replace` (`:745-757`), `merge`
  restricted to the OC8 allowlist and refusing identity keys
  (`:224-233`, `:575-619`), `delete` (`:741-744`) and `add`
  (`:650-727`); explicit `SourceSelection` resolution for importer
  `SourceMismatch`es (`:82-99`, `:240-283`, `:771-814`); full
  `MergeReport` with prior provenance and per-path supersession
  (`:296-345`, `:843-862`).
- `validate_hooks` (`pyqemu/overrides.py:962-975`, binding
  `pyqemu/overrides.py:890-959`): machine-level hooks are
  construction-time only (`:915-918`), Python device runtime hooks must
  name a `Peripheral` method of the device's `python.class_ref` class
  (`:934-951`), and C/`svd_stub` register/field hooks are accepted under
  OC6-B (`:952-957`).
- `RegisterDispatcher` (`pyqemu/overrides.py:1123-1346`): field masks
  win over the register masks on the bits fields cover
  (`pyqemu/overrides.py:1067-1101`); non-native accesses or actions
  raised `RegisterSchemaError` unless a replace hook covers them
  (`:1085-1096`; per-register diagnostics since `qemu:U279`); reset
  restores `reset` masked to width and clears hook
  state (`:1185-1194`); the no-hook fast path invokes no Python callback
  (`:1243-1249`); hook order is before, default, replace, after, observe
  (`:1307-1346`); the callback boundary catches `BaseException` and
  returns a `MemTxResult`/`HookFailure` (`:1104-1120`, `:1273-1298`).
- Verification actually run (canonical after integration):
  `PYTHONPATH=.:python:python/wheels/qemu_qmp-0.0.6-py3-none-any.whl
  python3 -B tests/pyqemu/test_overrides.py` -> Ran 50 tests OK;
  `test_ir.py` 21 OK; `test_svd.py` 66 OK (skipped=6);
  `test_catalogue.py` 30 OK (skipped=1); `git diff --cached --check`
  clean; `scripts/checkpatch.pl --no-signoff` -> 0 errors, 1 expected
  `MAINTAINERS` warning (no `pyqemu/` entry); meson `--no-rebuild
  pyqemu-overrides pyqemu-ir pyqemu-svd pyqemu-catalogue` -> 4/4 OK in
  `/tmp/opencode/qemu-cfg-u23` (worktree). Dual review
  (`qemu-reviewer-heavy-primary`, `qemu-reviewer-secondary`) both
  APPROVE WITH COMMENTS after one REQUEST CHANGES round; low notes
  applied.
- Resolved by the user on 2026-12-20 (signed work orders; D40 is
  implemented by `qemu:U279`, subsection "U279 D40 B implementation"
  below): `qemu:D38` option B extends the v0 override target
  grammar to machine memory, clocks, buses and irq_links, controllers,
  and device clock_out/bus/bus_address, in addition to the OC8 merge
  allowlist (implemented by `qemu:U278`, subsection "U278 D38 B
  implementation" below; `qemu:U24` consumes it);
  `qemu:D39` option A resets to `reset` masked to register width and
  treats `reset_mask` as validation metadata (current Python model,
  matching QEMU `register_reset`; no implementation change);
  `qemu:D40` option B moves `SourceSelection`/`SourceMismatch` into
  `pyqemu.ir`, extends hook/override deletion, and reports per-register
  diagnostics instead of one whole-block `RegisterSchemaError` (work
  order `qemu:U279` with tests, updating sections 2.5 and 5; `qemu:U24`
  consumes it). U279 replaced the U23 pre-sign-off shapes for D40 and
  U278 those for D38; see `.agents/decisions.md` D38-D40.

### U257 generic register block (2026-12-19)

The `svd_stub` implementation is the fork's `pyqemu-regblock` sysbus
device, in the shared core next to `pyqemu-peripheral`
(`pyqemu/qemu/pyqemu-regblock.c`, `pyqemu/qemu/meson.build:115-122`).

- **Descriptor (OC4-B, D18).** `pyqemu.regblock.descriptor(source,
  size=, origin=)` (`pyqemu/regblock.py:135-202`) turns frozen IR into a
  frozen `RegBlockDescriptor`. It holds the region name (`block.id`),
  size, endianness, the log prefix `device` (the device id, as in
  `RegisterDispatcher` diagnostics), and one `RegSpec` per register
  (name, offset, width, reset, `ro`/`wo`/`w1c`/`cor` masks). Sources:
  - an `svd_stub` `DeviceNode` (preferred). Another `impl` is
    `SchemaError`; a runtime hook was `UnsupportedHookError` until
    U266, which puts its register/field hooks into the descriptor.
  - a `pyqemu.svd.SvdPeripheral`.
  - a bare `RegisterBlock`. The caller then guarantees `svd_stub` and no
    runtime hook, because a block carries neither.
- **Region size.** By default the region ends at the furthest register
  or address block (`_extent`, `pyqemu/regblock.py:118-132`).
  `AddressBlock.base` is absolute (`pyqemu/svd.py:1115-1135`), so
  address blocks count relative to an origin: `origin=`, or an
  `SvdPeripheral`'s `base`. The origin is never guessed. A block that has
  address blocks but no origin needs `size=`, and an address block below
  the origin is `RegisterSchemaError`.
- **Masks.** The masks and diagnostics come from
  `pyqemu.overrides.register_rules` (`pyqemu/overrides.py:1310-1334`,
  called at `pyqemu/regblock.py:284`); `register_masks`
  (`pyqemu/overrides.py:1337-1346`) is its `.masks` view. Both share
  `_block_regs`/`_Reg` (`pyqemu/overrides.py:1245-1267`, `:1180-1242`)
  with `RegisterDispatcher`, so there is one rule set. An overlap is
  `RegisterConflictError` and fails the whole block. A non-native
  access or action was `RegisterSchemaError` for the whole block until
  `qemu:U279` implemented D40 option B (signed 2026-12-20): now it is a
  per-register/field `REG-UNMODELLED` diagnostic
  (`RegBlockDescriptor.diagnostics`), its register is left out of the
  descriptor (the C block answers it as uncovered) and the rest of the
  block is built, as in the dispatcher (section 2.5). `reset` is masked to
  the register width and `reset_mask` is validation metadata, not
  applied (D39 option A signed 2026-12-20, same as the dispatcher). No
  SVD is parsed at runtime.
- **Construction.** `Machine.add_register_block(block, name=, base=,
  priority=, container=, size=, origin=)` (`pyqemu/board.py:1686-1777`)
  creates the device and calls `_regblock_configure`
  (`pyqemu/qemu/_qemu.pyx:2732`) before realize. It then attaches and
  maps the device. If a later step fails, `_discard_device` destroys or
  closes the device, so the name can be reused.
- **C checks.** `pyqemu_regblock_configure`
  (`pyqemu/qemu/pyqemu-regblock.c:319`) re-checks the descriptor
  (`:230-298`: names, widths, bounds, masks inside the width, endianness
  and flags; overlaps at `:351`) and copies it. Realize maps sysbus
  MMIO 0 and resets the registers.
- **Register API mapping.** Each register is a `RegisterInfo` with its
  own `RegisterAccessInfo` (`name`, `addr`, `reset`, `ro`, `w1c`,
  `cor`; `rsvd`, `unimp` and the callbacks are zero) and backing storage
  of its width (OC1-A). `register_init_block*` and `register_*_memory`
  are not used: they need one data size per block (with no 16-bit
  variant) and an exact address match. Instead, the device's own
  `MemoryRegionOps` (valid/impl 1-8 bytes, unaligned) finds the one
  register that contains the access (`prb_find`, `:118`). It builds the
  byte-lane mask for the block's endianness and calls
  `register_read`/`register_write` with it (`:172-206`). Write-only bits
  are masked to 0 after the read. This reproduces the lane semantics of
  `RegisterDispatcher`.
- **Reset.** `register_reset` runs for every register at realize and in
  the resettable hold phase (`:485-537`).
- **Uncovered access (D3, OC2).** An access that falls inside no
  register (a hole, or an access that straddles two registers) reads 0
  or is ignored. `prb_uncovered` (`:158-170`) counts it per device and
  logs `LOG_GUEST_ERROR` with the device-id prefix and a
  `PRB_FMT_UNCOVERED_*` format string (`:63-67`). Since U259 the log
  goes through the rate-limited sink (below).
- **Link.** `hw/core/register.c` is in a target's selection only under
  `CONFIG_REGISTER` (for example, x86_64-softmmu does not select it).
  `pyqemu/qemu/meson.build:53-71` therefore adds it to the shared-core
  set once and keeps it out of each target's rest. A target without
  `CONFIG_REGISTER` then also registers `qemu-register-array`. Without
  this, the register functions would be missing from the core and would
  be left to the extension's symbol resolution (`pyqemu-symbols`,
  import). The core link itself does not fail, because it uses
  `b_lundef=false`.
- **D1.** All state lives in the device instance: the descriptor copy,
  tables, storage and counters. Only the `TypeInfo`, the class's saved
  parent reset phases and the const vmsd are static.

Attachment points provided here, and the follow-on work they leave:

- **U259** (rate-limited sink): `prb_uncovered` is the only call site.
  The format strings are the grouping keys, and the per-device counters
  are the totals (`pyqemu_regblock_stats`, `_regblock_stats`). Delivered
  by U259 (next subsection).
- **U261** (VMState, OC7-A): storage is one typed array per width
  (`data8/16/32/64` with counts `n8..n64`; `:106-110`), ready for
  `VMSTATE_VARRAY_UINT32` entries plus a descriptor check. In U257 the
  vmsd was `unmigratable` (`:550-553`), a scaffold choice, not the OC7-A
  outcome. Delivered by U261 (subsection "U261 VMState table" below).
- **U266** (OC6-B hooks): in U257, `PYQEMU_REG_HOOKED` was reserved and
  refused by the device, and `descriptor()` refused a `DeviceNode` with
  runtime hooks; every `RegisterAccessInfo` had NULL callbacks.
  Delivered by U266 (subsection "U266 per-register/field hooks"
  below): the callbacks on hooked registers only, the "before" read
  branch, and the callback-cost measurement.

Verification: `tests/pyqemu/test_regblock.py` (meson
`pyqemu-regblock-arm-softmmu`) ran in the ASan+UBSan arm-softmmu tree
`qemu-wt-u257-build`. It covers:

- the descriptor sources, the absolute-address-block size rule
  (including the `rich.svd` import), and the `impl`/hook refusals;
- a little-endian block of mixed widths and a big-endian block, with
  reset values, RO/W1C/COR/WO, byte lanes and three uncovered accesses
  (logged with the device-id prefix and counted);
- device and machine reset, the then-unmigratable vmsd (now migratable,
  U261) and the device's own descriptor checks;
- `Device.destroy` and a re-add under the same name, plus rollback after
  a map or attach failure;
- a comparison of every access with `RegisterDispatcher`.

The x86_64-softmmu tree `qemu-wt-u257-build-x86` (no `CONFIG_REGISTER`)
builds `pyqemu-x86_64-softmmu`, and `pyqemu-smoke`/`pyqemu-symbols` pass
there.

The `:NNN` references in this subsection are to
`pyqemu/qemu/pyqemu-regblock.c` as committed by U257 (`e72ccc9527`);
U259 shifted the lines below the format strings.

### U259 rate-limited warning sink (2026-12-20)

OC2 for the `svd_stub` register block, in
`pyqemu/qemu/pyqemu-regblock.c`: formats, key enum and policy comment
at `:70-115`, sink at `:222-328`, exit notifier at `:673-685` (realize,
removal) and `:687-720` (unrealize, reset, finalize). The user signed
the policy choices on 2026-12-20: host realtime window, flush at QEMU
exit, reset re-arms, and no summary line when nothing was suppressed.

- **Key.** Each format string (`PRB_FMT_UNCOVERED_READ`/`_WRITE`) has
  one `PrbWarnKey` (`PRB_WARN_READ`/`_WRITE`). `prb_uncovered` passes
  that key to `prb_warn()`, and `prb_warn_log()` maps it back to the
  literal format in its own `qemu_log_mask()` call, so `-Wformat` checks
  every call. A group is one format string, never the expanded text or
  the address: many addresses with one format collapse into one group.
  The group table is `warn[PRB_WARN_NKEYS]`, sized by the enum.
- **Policy.** Per device and per format, the normal path logs at most
  `PRB_WARN_BURST` (10) messages in a window of `PRB_WARN_WINDOW_NS`
  (1 s) of host time (`QEMU_CLOCK_REALTIME`). The window starts at its
  first message. Within that budget, the log is exactly the pre-U259
  output. Past the budget, a group logs only its first message, with a
  notice, and its last message, with the counts if any message was
  suppressed. Both are logged in full like the normal path.
  - The next message of the format in the window starts the group. It
    is logged, then `<dev>: more than 10 similar messages per second;
    suppressing`.
  - Later messages are counted, and only the arguments of the last one
    are kept.
- **End of a group.** A group ends at any of these points:
  - the first message of the format after the window. It ends the old
    group, opens a new window and is logged in full.
  - device reset (`prb_reset_hold`), which also restarts the window.
    This includes the machine-ready system reset after `build()`.
  - unrealize, then finalize.
  - QEMU exit. A per-device exit notifier, added at the end of realize
    and removed in unrealize (or finalize), runs from QEMU's `atexit`
    handler with the BQL.

  At its end, a group of G >= 2 messages logs its last message,
  rendered from the saved arguments. When G >= 3 it then logs
  `<dev>: S similar messages suppressed (G in the group, T in total)`,
  where S = G - 2. A group of one (first message and notice) logs
  nothing more. T is the per-device count of the format
  (`uncovered_reads`/`_writes`) just after the group's last message. A
  message that ends a group by the window is therefore not included in
  T. An ended group is cleared, so a later end point logs nothing: no
  line is logged twice.
- **Totals.** Suppression never changes the counters that
  `pyqemu_regblock_stats()`/`_regblock_stats` report.
- **Cost.** With `LOG_GUEST_ERROR` off, the sink returns after the
  counters are updated. With it on, it reads the realtime clock once.
- **D1.** The state is `PyqemuRegBlock.warn[]` (one `PrbWarnGroup` per
  key, with no allocation) plus the device's own `Notifier`. There is no
  global, no new exported symbol and no new accessor: the tests check
  the log text and the existing stats.

Verification, in the ASan+UBSan arm-softmmu tree `qemu-wt-u259-build`,
with the meson test environment (`ASAN_OPTIONS=detect_leaks=0:
abort_on_error=1`, `UBSAN_OPTIONS=halt_on_error=1:print_stacktrace=1`):

| Command | Result |
|---|---|
| `scripts/checkpatch.pl --no-signoff <staged diff>` | 0 errors, 0 warnings |
| `git diff --cached --check` | clean |
| `ninja -C qemu-wt-u259-build pyqemu-arm-softmmu qemu-system-arm` | rc 0, no compiler warnings |
| `qemu-wt-u259-build/run meson test --no-rebuild pyqemu-regblock-arm-softmmu` | 1 OK (1.73 s); 6/6 test functions PASS |
| `qemu-wt-u259-build/run meson test --no-rebuild --suite pyqemu` | 18 Ok, 0 Fail, 4 Skipped |

The 4 skipped tests (performance, lockstep, link and link-net, exit 77)
lack the protobuf runtime. The isolation and subprocess tests launch
`qemu-system-arm`. With `--no-rebuild`, build that target first, as
above; without it, those two tests fail with `FileNotFoundError`.

`tests/pyqemu/test_regblock.py` covers the sink with two tests. They
share one child process of about 2 s, which includes a real 1.1 s
`time.sleep`.

`test_rate_limit` uses the device `hot`:

- 40 reads at 40 addresses and 3 writes. The log holds 10 full reads,
  the group's first message and the notice, then the 3 writes
  unchanged.
- A device reset logs the last read (`0x19c`) and `28 ... (30 in the
  group, 40 in total)`. The stats are `{40, 3}`.
- 16 more reads log a full window again.
- After the 1.1 s sleep come 13 more reads. The first of them ends the
  group, with `4 ... (6 in the group, 56 in total)`, and opens a new
  window. In that window, 10 reads are logged in full, then the first
  message and the notice.
- `Device.destroy` (unrealize) logs `1 ... (3 in the group, 69 in
  total)`. Nothing about `hot` is logged after it.

`test_rate_limit_devices` runs after the machine-ready reset, so that
reset cannot end the groups early. It uses the devices `isoa` and
`isob`:

- 13 interleaved reads on each device. Each device has its own budget,
  group and notice.
- A reset of `isoa` ends only its group.
- A group of one (11 reads): the reset logs nothing more.
- A group of two (12 reads): the reset logs the last read and no
  summary.
- 13 writes on `isoa`, with 3 reads between the first ones. The write
  format crosses its budget: 10 full writes, then the first message and
  the notice. The 3 reads, which use the other format, are logged in
  full. The reset logs the last write and `1 ... (3 in the group, 13 in
  total)`. The stats are `{39 reads, 13 writes}`.
- The open group of `isob` is logged exactly once after the last
  marker, by the exit notifier, after `m.close()`.

Evidence:

- Before U259, the first `test_rate_limit` ran against the old C code
  and failed (`FAIL test_rate_limit`): that code logged all 40 reads.
- Each mutant below was built and run with the
  `pyqemu-regblock-arm-softmmu` command above, then reverted:

| Mutant | Failing tests |
|---|---|
| no `qemu_add_exit_notifier` | `test_rate_limit_devices` (no exit tail) |
| a static shared `PrbWarnGroup` table | `test_rate_limit_devices` |
| a 10 s window | `test_rate_limit` (window phase) |
| summary for any group (`count >= 1`) | `test_rate_limit_devices` (groups of one and two) |
| last message only from G >= 3 | `test_rate_limit_devices` (group of two) |
| writes keyed as `PRB_WARN_READ` | `test_device`, `test_rate_limit`, `test_rate_limit_devices` |

- Dropping the notifier removal in unrealize/finalize is not detected.
  The harness never finalizes a destroyed device before exit, because
  the handles leak at `qemu_cleanup()`, so the stale notifier does not
  read freed memory under ASan. The removal follows the
  `hw/usb/host-libusb.c` pattern.

Residual: the burst phases assume that each group's accesses fit inside
1 s of host time. The whole child runs in about 2 s under ASan,
including the 1.1 s wait; the phase durations were not measured. A host
stalled for more than 1 s would split a group and fail the test.

### U261 VMState table (2026-12-20)

OC7-A for the `svd_stub` register block, in
`pyqemu/qemu/pyqemu-regblock.c` (`prb_fingerprint`, `prb_fp_load`/
`prb_fp_save`, `prb_vmstate`). Reset stays `register_reset`.

- **Fields.** `prb_vmstate` (`pyqemu-regblock`, version 1, minimum 1)
  holds, in order: the 32-byte descriptor fingerprint `fp` (a custom
  `VMStateInfo` through `VMSTATE_BUFFER_UNSAFE_INFO`), then
  `VMSTATE_VARRAY_UINT32` over `data8/n8`, `data16/n16`, `data32/n32`
  and `data64/n64`. The arrays are in register-offset order. A
  `VMSTATE_VARRAY_UINT32` does not send its count; the loader uses the
  destination's own count. So the fingerprint has to come first: it
  proves the counts equal before any array is read. The arrays are not
  `VMS_ALLOC`: the loader fills the destination's own storage in place,
  so each `RegisterInfo.data` pointer stays valid.
- **Fingerprint.** SHA-256 (`GChecksum`) over the tag
  `pyqemu-regblock descriptor v1`, the block name, the log prefix
  (device id), the size, the endianness, the register count, and for
  every register in offset order: name, offset, width, reset, `ro`,
  `wo`, `w1c`, `cor` and `flags`. Integers are 64-bit big-endian and
  strings are length-prefixed, so the input is unambiguous and the same
  on every host. It is computed once by `pyqemu_regblock_configure` and
  kept per instance (D1); there is no global.
- **Why the names are in it.** A sysbus device has no device path
  (`qdev_get_dev_path` is NULL), so its section id is just
  `pyqemu-regblock` with an instance id taken in realize order. Without
  the names, two blocks of one layout realized in the other order would
  swap their state silently. With them, the stream is refused.
- **Load failure.** `prb_fp_load` compares the fingerprint and fails
  with `pyqemu-regblock <prefix> (block <name>): the incoming register
  state is of another descriptor (fingerprint <16 hex>..., here <16
  hex>...); not loaded`. The migration core prefixes it with `error
  while loading state for instance 0x<n> of device 'pyqemu-regblock'`.
  The load stops before the arrays of that block. Earlier sections are
  already loaded, as for any failed incoming migration.
- **Not migrated.** The uncovered-access counters and the OC2 sink's
  state are host-side diagnostics.
- **`run()` on an incoming machine.** `_run_main_loop`
  (`pyqemu/qemu/_qemu.pyx`) no longer calls `vm_start()` when the run
  state is `inmigrate`: starting the VM first moved it to `running`, so
  `migrate-incoming` refused (`'-incoming' was not specified`), and it
  would have run the guest before its state arrived. QEMU's own main
  loop leaves the start to the migration. `-incoming defer` reaches a
  pyqemu machine only through the private `Machine._local` extra
  arguments (pyqemu uses `-preconfig`, which allows only `defer`). No
  public option was added.

Test: `test_migration` in `tests/pyqemu/test_regblock.py`
(`regblock_build.py`: `MIG_*`, `mig_blocks`). It uses one child process
per machine, a QMP unix socket (`-qmp unix:...,server=on,wait=off`) and
a small JSON client in the test; the CPU is `start-powered-off`, so no
guest code runs.

- The source builds `mig` (little-endian, 8/16/32/64 bits, RO field,
  W1C field, a writable COR register `EVT`, a WO register), `migbe` and
  `migbe2` (big-endian, 8/16/32 bits, one layout under two names). It
  writes non-reset values through MMIO (`MIG_WRITES`) and `migrate`s to
  `file:<tmp>/state.mig`. `query-migrate` reaches `completed`. A peek
  after the save still shows `EVT` = `0x5aa5`, so the save never read a
  clear-on-read register.
- The destination (`-incoming defer`, the same blocks) starts with the
  reset values and runs `migrate-incoming file:...` with `exit-on-error`
  false. `query-migrate` reaches `completed` and `query-status` is
  `paused` (`-S`). After `quit`, `_regblock_peek` shows the source's
  values for all 11 registers. Guest reads show `CTRL` = `0x12abcdef`,
  then `EVT` = `0x5aa5` and `0` (clear on read).
- Three mismatched destinations each reach `failed` with the error
  above, and the refused block keeps its reset values: `reset` (one
  reset value changed, same counts) and `extra` (one more register) are
  refused at `mig`; `swap` (`migbe2` realized before `migbe`) is refused
  at `migbe2`, instance 0x1.
- `test_device` now asserts that `_savevm_blocked()` is `None` for a
  machine with only register blocks. `test_peripheral` still asserts the
  Python peripheral blocks savevm.

Verification, in the ASan+UBSan arm-softmmu tree `qemu-wt-u261-build`
with the meson test environment (`LD_PRELOAD=libasan.so`,
`ASAN_OPTIONS=detect_leaks=0:abort_on_error=1`,
`UBSAN_OPTIONS=halt_on_error=1:print_stacktrace=1`). Every child's
stderr is checked for sanitizer reports.

| Command | Result |
|---|---|
| `scripts/checkpatch.pl --no-signoff <staged diff>` | 0 errors, 0 warnings |
| `git diff --cached --check` | clean |
| `ninja -C qemu-wt-u261-build pyqemu-arm-softmmu qemu-system-arm` | rc 0, no compiler warnings |
| `qemu-wt-u261-build/run meson test --no-rebuild pyqemu-regblock-arm-softmmu` | 1 OK (3.3 s); 7/7 test functions PASS |
| `qemu-wt-u261-build/run meson test --no-rebuild --suite pyqemu` | 18 Ok, 0 Fail, 4 Skipped |

The 4 skipped tests (performance, lockstep, link, link-net; exit 77)
lack the protobuf runtime, as for U259.

Evidence that the test detects the defect, each mutant built, run with
the `pyqemu-regblock-arm-softmmu` command and reverted:

| Mutant | Failing tests |
|---|---|
| the U257 vmsd (`.unmigratable = 1`) | `test_device` (savevm blocked), `test_migration` |
| the fingerprint compare skipped | `test_migration` (`reset` destination completed) |

Residuals:

- The section is matched by realize order, not by a stable device id.
  The fingerprint refuses a different order but cannot re-associate
  it; a machine description must realize its blocks in the same order
  on both sides.
- The check runs per incoming section, because QEMU's load is driven
  by the stream. A destination-only block (one the source stream has no
  section for, for example a destination with more blocks than the
  source) is not detected: the load completes and that block keeps its
  reset values. A source block with no destination section fails the
  load in the migration core (`Unknown section or instance`), not
  in this check.
- The fingerprint includes the reset values, the block name, the log
  prefix (device id) and the size, besides the layout and masks. Any
  change to one of them, such as an SVD reset-value fix or a rename of
  the block or device, makes older streams fail to load, by design.
  Accepting such streams would need a versioned compatibility rule;
  that is a migration-compatibility decision, not made here. A change
  of the fingerprint input itself (a new descriptor field) also renames
  `PRB_FP_TAG`.
- Only an arm-softmmu tree was run; the x86_64 tree (no
  `CONFIG_REGISTER`) was not rebuilt for U261.

### U266 per-register/field hooks (2026-12-20)

OC6-B (the D18 exception) for the `svd_stub` register block: runtime
Python hooks on registers and fields of a C block, through the QEMU
Register API callbacks, with the Python-peripheral boundary and the
no-hook fast path unchanged. The hook representation is the IR `Hook`
as signed (section 2.5); U266 changes no override target, reset rule,
`SourceMismatch` placement or hook attachment shape. Those choices were
signed by the user on 2026-12-20 as `qemu:D38` option B (work order
`qemu:U278`), `qemu:D39` option A (no code change) and `qemu:D40`
option B (work order `qemu:U279`, implemented since: an unmodelled
register and its hooks are left out of the descriptor with
`REG-UNMODELLED`/`REG-HOOK-UNBOUND` diagnostics). Semantics are
those of `RegisterDispatcher`
(U23): order before, default, replace, after, observe, register hooks
before field hooks; same `HookContext`, same result checks.

- **Descriptor** (`pyqemu/regblock.py`). `descriptor(DeviceNode)` no
  longer refuses runtime hooks. If the node has one, its hooks are
  validated by `validate_hooks` on a one-device `MachineIR` (a
  device-level runtime hook on a C block stays `UnsupportedHookError`,
  a target outside the node `UnknownReferenceError`). The
  register/field runtime hooks become `RegHook`s (IR hook, descriptor
  index, IR register, IR field) in `RegBlockDescriptor.hooks`, and
  their registers get `RegSpec.flags`. As in the dispatcher, the bits
  a `replace` hook covers get no Register API mask and may carry a
  non-native rule: `register_masks(..., replaced=)` and the new
  `replace_keys()` (two replace hooks on one target:
  `UnsupportedHookError`), shared with `RegisterDispatcher`.
  Construction hooks alone leave the block unhooked. A bare
  `RegisterBlock` or `SvdPeripheral` still has no hooks.
- **Flags** (`pyqemu-regblock.h`). `PYQEMU_REG_HOOKED` plus one bit
  per attachment point: `PYQEMU_REG_HOOK_BEFORE`, `_REPLACE`, `_AFTER`
  (after or observe). The device refuses `HOOKED` without a phase bit,
  a phase bit without `HOOKED`, and unknown bits. The flags are in the
  U261 fingerprint already, so hooked and unhooked descriptors differ.
- **C dispatch** (`pyqemu-regblock.c`). A block with no hooked
  register keeps `ops.read = prb_read`, `ops.write = prb_write` and
  NULL callbacks in every `RegisterAccessInfo`: the fast path is the
  U257 code, byte for byte (`prb_read`/`prb_write` are unchanged by
  the diff). A block with a hooked register gets
  `read_with_attrs`/`write_with_attrs` (`prb_read_hooked`,
  `prb_write_hooked`), so a hook can fail the access with a
  `MemTxResult`; an access to a register without hooks falls through to
  `prb_read`/`prb_write`. Only hooked registers get callbacks, by flag:
  `pre_write` (before, replace), `post_write` (after, observe),
  `post_read` (replace, after, observe). The "before" read hooks run in
  `prb_read_hooked` ahead of `register_read`. Each attachment point is
  one `PyqemuRegHookOps.access(phase, PyqemuRegHookAccess *)` call:
  `READ_BEFORE`, `POST_READ` (input: the whole register's default read
  value, stored value with clear-on-read already applied, WO bits 0),
  `PRE_WRITE` (input: the Register API's new value; result stored),
  `POST_WRITE` (input: the stored value; an `after` result is stored).
  The in-flight access is `PyqemuRegBlock.hook_cur`, so
  `register_reset()`'s `post_write` (realize, reset) runs no hook, and
  an access to a hooked register of the block that arrives while a
  hook runs is `MEMTX_ACCESS_ERROR` without Python. An access to a
  register without hooks in the same block is not refused: it falls
  through to `prb_read`/`prb_write` and calls no hook. (Reaching either
  from a hook already needs the private low level: `pyqemu.board`
  refuses every wrapper call from a hook.)
- **Failure semantics** (the model's). A failed `before` or write
  `replace` leaves the register unchanged (`pre_write` returns the old
  value; `post_write` is skipped). A failure after the commit of a
  write keeps it, including earlier `after` results. A failed read
  returns 0 with the error and keeps a clear-on-read already done. A
  `PeripheralAccessError` keeps its `result` (1..7); any other
  exception, and a bad `replace`/`after` result, is `MEMTX_ERROR`.
- **Boundary** (`_qemu.pyx`, `_RegHookBinding`, `_rh_*_cb`). The same
  machinery as `_PeripheralBinding`: `noexcept with gil` trampolines
  that check the BQL first (without it: `MEMTX_ACCESS_ERROR` or no
  reset, no Python), bracket the call with `pyqemu_pp_enter/leave` (so
  `pyqemu.board` refuses every wrapper call from a hook with
  `RuntimeError`), and catch `BaseException` in the method body. The
  device holds one binding reference, released once at unrealize,
  finalize or `Machine.close()` (U274, residuals below) by
  `_rh_release_cb` (now with the GIL, otherwise a pending call;
  nothing once Python is finalizing or QEMU was cleaned up, as
  `_pp_release_cb`). The binding calls a `RegisterHooks` (pure Python,
  `pyqemu/regblock.py`), which imports the callables at construction
  and runs each phase through `_run_hook`, the hook call factored out of
  `RegisterDispatcher._call` (one implementation for model and device).
  It records failures (`failures`, `last_failure`; the first on
  stderr) and never raises.
- **Reset.** The device's reset hold phase resets the registers, then
  calls `ops->reset`: every hook gets a fresh `state` (the model's
  rule). No hook runs on reset.
- **Construction.** `Machine.add_register_block` builds the
  `RegisterHooks` before creating the device (a callable that does not
  import is `UnsupportedHookError` before QEMU is touched), configures,
  then `_regblock_bind_hooks`; realize refuses a hooked block without
  a binding. `Device.register_hooks` returns the runner on the wrapper
  that call returned (`hook_state(id)`, `failures`, `last_failure`).
- **D1.** All hook state is per instance: the binding, `hook_cur` and
  `hook_calls` in the device, the hook `state` dicts in the
  `RegisterHooks`. The only statics are the immutable `_rh_ops` table
  (like `_pp_ops`) and the existing thread-local callback depth.
- **Test accessor.** `pyqemu_regblock_hook_info` /
  `_regblock_hook_info` (tests): how many registers have a callback in
  their `RegisterAccessInfo` (read from the tables, not the flags),
  whether the block's ops are the hooked ones, and the number of hook
  phases called. `_regblock_close_all()` (tests, U276) runs the release of
  `Machine.close()` without the `qemu_cleanup()` that follows it there.

Tests (`tests/pyqemu/test_regblock.py`, meson
`pyqemu-regblock-arm-softmmu`; blocks and hooks in
`tests/pyqemu/regblock_build.py`, `HK_*`, `HKBE_*`, `COST_*`):

- `test_hooks`: the `hk` block (12 runtime hooks: register before,
  after, observe; a field before; a register replace on a write-once
  register; a field replace implementing W1S next to a plain and a COR
  field; failing hooks; a re-entrant hook; an observe on a COR
  register) and the big-endian `hkbe` block, accessed through
  `Machine.memory` in a child process, and `hkb`, a register with only
  a `before` hook that succeeds (the default write and clear-on-read
  proceed). Every access's (MemTxResult, value), the stored values,
  and the recorded contexts and state of every hook except `re` equal
  `RegisterDispatcher` over the same IR hooks. `re` is skipped there:
  its wrapper call fails with `RuntimeError` on the device but with
  `IndexError` in the model, which has no machine; both fail the
  access with `MEMTX_ERROR`, and `test_hook_errors` checks the
  device's `RuntimeError`.
- `test_hook_fast_path`: the U257 block and a hooked node's block
  passed bare report no callback, the plain ops and 0 hook calls before
  and after their accesses; the hooked block reports 6 hooked
  registers; accesses to its register without hooks call no hook
  phase and match the model; an unconfigured device reports no
  callback and not the hooked ops; the C flag checks and the bind
  refusals.
- `test_hook_errors`: a raising `before` (write not committed), an
  `after` returning a str (write committed), a `PeripheralAccessError`
  with `MEMTX_DECODE_ERROR`, a wrapper call from a hook (refused with
  `RuntimeError`, the access `MEMTX_ERROR`), 6 failures recorded by
  the runner, the first on stderr. The binding's own boundary
  (`_RegHookBinding`), with the runner's `access` replaced on the
  instance: a non-int result and an out-of-range result (9) on
  `POST_WRITE` each fail the access with `MEMTX_ERROR`, count in
  `.errors` (2), the first on stderr, and the out-of-range result's
  value is not stored. A device reset calls no hook and clears every
  hook's state; destroy releases the binding.
- `test_hook_cost`: runs `regblock_bench.measure` (below) with counts
  500/2500, once. The children check the hook count, the vCPU thread
  and the fast path's 0 hook calls; the timings are printed, not
  asserted.

Callback-cost measurement (`tests/pyqemu/regblock_bench.py`, after
`peripheral_bench.py`). Three 32-bit reads: `hooked` (register R of
`cost`, one observe hook that counts its calls), `unhooked` (register Q
of the same block: hooked ops, no hook) and `plain` (register R of
`costp`, a block without hooks: the fast path). Each from a guest loop
on the vCPU thread (one child per count, `Machine.run()` timed) and
from the building thread (`Machine.memory.read`, which holds the GIL).
Per-read cost is the slope between the two counts.

Configuration: Intel Core i9-9900K (16 threads, up to 5.0 GHz, scaling
on), Linux 7.0.0-48-generic, gcc 15.2.0, Python 3.14.4, ASan+UBSan
arm-softmmu tree `qemu-wt-u266-build` (`--enable-debug`, so -O0,
debug TCG/mutex/graph-lock), load average about 5 during the run.
Command (from the worktree):

```
LD_PRELOAD=/usr/lib/gcc/x86_64-linux-gnu/15/libasan.so \
ASAN_OPTIONS=detect_leaks=0:abort_on_error=1 \
UBSAN_OPTIONS=halt_on_error=1:print_stacktrace=1 \
PYQEMU_PKGDIR=/media/2TB/mouse/qemu/qemu-wt-u266-build/pyqemu \
/media/2TB/mouse/qemu/qemu-wt-u266-build/pyvenv/bin/python3 \
    tests/pyqemu/regblock_bench.py --repeat 3
```

Raw elapsed ns (counts 2000, 12000):

| repeat | vCPU hooked | vCPU unhooked | vCPU plain |
|---|---|---|---|
| 0 | 121505424, 1005018755 | 71502706, 673138461 | 81654173, 781164797 |
| 1 | 110997308, 936050034 | 71587531, 686301516 | 70676775, 666965924 |
| 2 | 111961526, 972527620 | 68428282, 663630483 | 68346426, 696137080 |

| repeat | main hooked | main unhooked | main plain |
|---|---|---|---|
| 0 | 18424079, 86305750 | 4599124, 26215340 | 4030612, 30276629 |
| 1 | 15495583, 86249632 | 4384186, 27311796 | 4262099, 25854373 |
| 2 | 14347903, 79704084 | 4149851, 24198048 | 3786528, 22843269 |

Slopes, ns per read (median of 3; per repeat in brackets):

| | hooked | unhooked | plain | hooked - plain | unhooked - plain |
|---|---|---|---|---|---|
| vCPU | 86057 [88351, 82505, 86057] | 60164 | 62779 | 22876 [18400, 22876, 23278] | -3259 [-9787, 1842, -3259] |
| main | 6788 [6788, 7075, 6536] | 2162 | 2159 | 4630 [4164, 4916, 4630] | 99 [-463, 134, 99] |

Reading: on this sanitizer/-O0 build, one hooked read costs about
4.6 µs more than a plain one from the building thread and about
18-23 µs more from the vCPU thread (which, like a peripheral callback,
also creates a Python thread state per callback, U233). For a register
without hooks in a hooked block, the extra `prb_find` and branch of the
hooked ops cost too little to resolve on this build: the measured
difference from the fast path was -9.8 to +1.8 µs on the vCPU and -0.5
to +0.2 µs on the main thread in these runs, and a review run saw
about +8.8 µs on the vCPU over a 36 µs base. That shows no large
cost; it does not show that the two paths cost the same. The vCPU
slopes are noisy (the plain slope varied 60-70 µs
across repeats on a loaded host), and absolute values are an
ASan/-O0 artefact: they bound the relative cost only, they are not a
release-build figure. `test_hook_cost` in the meson run of the gates
below printed, at 500/2500: vCPU hooked - plain 23299 ns, main
5133 ns, unhooked - plain -2200 and +130 ns (an earlier run: 20903,
4729, -1721, -277).

Verification, in `qemu-wt-u266-build` (configured as the U261 tree:
`CYTHON=/media/2TB/mouse/qemu/toolchains/pxdgen-venv/bin/cython
configure --target-list=arm-softmmu --enable-debug --enable-asan
--enable-ubsan --enable-python-bindings --enable-pxdgen
--disable-docs --pxdgen-libclang=... --pxdgen-program=...`; the
dtc/keycodemapdb/berkeley-* subprojects copied from `qemu-wt-u261`),
meson test environment `LD_PRELOAD=libasan.so`,
`ASAN_OPTIONS=detect_leaks=0:abort_on_error=1`,
`UBSAN_OPTIONS=halt_on_error=1:print_stacktrace=1`; every child's
stderr is checked for sanitizer reports:

| Command | Result |
|---|---|
| `scripts/checkpatch.pl --no-signoff <staged diff>` | 0 errors, 1 warning (new file `tests/pyqemu/regblock_bench.py`, MAINTAINERS: no `pyqemu/` entry, as before) |
| `git diff --cached --check` | clean |
| `ninja -C qemu-wt-u266-build pyqemu-arm-softmmu qemu-system-arm` | rc 0, no compiler warnings (forced rebuild of `pyqemu-regblock.c` and `_qemu.pyx`) |
| `qemu-wt-u266-build/run meson test --no-rebuild pyqemu-regblock-arm-softmmu` | 1 OK (6.6 s); 11/11 test functions PASS |
| `qemu-wt-u266-build/run meson test --no-rebuild --suite pyqemu` | 18 Ok, 0 Fail, 4 Skipped (performance, lockstep, link, link-net: no protobuf runtime) |

Mutants, each built and run with the `pyqemu-regblock-arm-softmmu`
command, then reverted:

| Mutant | Failing tests |
|---|---|
| hooked ops on every block (`if (true)`) | `test_hook_cost`, `test_hook_fast_path` |
| `post_write` on every register | `test_hook_fast_path` |
| hooks run from `register_reset()`'s `post_write` | `test_hook_cost`, `test_hook_errors`, `test_hook_fast_path` |
| failed `pre_write` commits the write | `test_hook_errors`, `test_hooks` |
| no `ops->reset` at device reset | `test_hook_errors` |
| no "before" read branch | `test_hook_errors`, `test_hooks` |
| `_run_hook` re-raises (no catch at the hook) | `test_hook_errors`, `test_hooks` |
| binding: out-of-range result not counted, value stored before the check | `test_hook_errors` |
| `hook_info` without the `configured` guard | `test_hook_fast_path` |

Residuals:

- **Migration of a hooked block: resolved by `qemu:U280`** (signed
  `qemu:D41` option C). The register storage migrates (U261) and so
  does the hook state a hook declares; see "U280 D41 C hook-state
  migration" below.
- No test runs a hooked access without the BQL (the
  `_peripheral_dispatch_without_bql` analogue); the C check
  (`prb_hook_ready`) and the trampoline check are there, not exercised.
- Resolved by `qemu:U274` (2026-12-20): `Machine.close()` used to
  leave a hooked block's binding to unrealize/finalize, which
  `qemu_cleanup()` never runs, so the binding, its runner and the hook
  callables leaked to exit. `_Construction.close()` now calls
  `pyqemu_regblock_close_all()` right after
  `pyqemu_peripheral_close_all()` (U229) and before `qemu_cleanup()`,
  on the building thread with the BQL and the GIL: it snapshots every
  `pyqemu-regblock` in the QOM tree (with references, no Python in the
  walk), then calls `prb_hook_release()` on each, which skips a block
  without a binding or released already (unrealized, finalized), so
  every binding is dropped exactly once; the count of releases is
  `_Construction._regblocks_closed` (private, for tests, as
  `_peripherals_closed`). The devices stay realized; after the close a
  hooked access is `MEMTX_ACCESS_ERROR` and a reset calls no hook.
  Not covered: a hooked block that is outside the QOM tree at close
  and still alive (unparented, with a reference held elsewhere) keeps
  its binding until finalize, as a peripheral does (`destroy` and the
  failed-construction paths unrealize or finalize it). Test:
  `test_hook_close` (`test_regblock.py`; the hook child adds `hkun`, a
  hooked block unrealized in the tree before the close): the close
  releases 3 bindings (`hk`, `hkbe`, `hkb`), their runners are freed
  (weak references dead after `gc.collect()`), `hkun`'s binding is not
  released again, and the U257 child, without a hooked block, reports
  0. With the close-all call removed from `_Construction.close()` it
  failed with
  `[0, [False, False, False], [False, False, False], True, 0]` (the
  U274 shape, whose last element was a `sys.getrefcount()` difference;
  U276 replaced it, below).
- Resolved by `qemu:U276` (2026-12-20), the U274 review notes:
  - **Post-close state.** `_regblock_close_all()` (`_qemu.pyx`, for
    tests, refused without the BQL/machine or inside a callback) calls
    `pyqemu_regblock_close_all()` on a machine that stays usable, since
    `Machine.close()` runs `qemu_cleanup()` right after it.
    `test_hook_post_close` (own child, the `hk` block): after the
    release (1, then 0 on a second call), reads and writes of the
    hooked CTRL, CNT, SET and EVT are `MEMTX_ACCESS_ERROR` with no hook
    phase (`hook_calls` unchanged) and nothing stored; PLAIN (no hooks)
    still reads and writes; a device reset and a machine reset restore
    the reset values, call no hook and leave the runner's hook state as
    it was (its `reset()` is not called); `binding.errors` stays 0; the
    later `Machine.close()` releases 0. Mutants: without
    `!p->hook_released` in `prb_hook_ready()` it fails on `hook_calls`
    (the access results alone do not show it: `prb_hook_call()`
    refuses too); without it in `prb_reset_hold()` the child stops on
    UBSan (`_rh_reset_cb` on the NULL opaque).
  - **Finalizer inside the close loop.** `test_hook_close_finalizer`
    (own child, three unmapped `hkb` blocks `fa`, `fb`, `fc`): `fa`
    and `fb` each hold, in a hook's `state`, an object whose `__del__`
    runs when the runner is freed by its binding's release inside
    `pyqemu_regblock_close_all()`, during `Machine.close()`. The first
    to run unparents the other block (its unrealize releases that
    binding, nested, and runs the second finalizer), waits for the RCU
    callbacks (`_drain_call_rcu()`: the bus drops its reference to a
    device that left it through `call_rcu()`), reads the QOM refcount
    (2: its own handle and the loop's snapshot) and drops its handle,
    so only the snapshot keeps the block alive until the loop reaches
    it. Checked: 2 releases counted (`fc` and the first), every binding
    released and every runner freed, both finalizers ran with the
    construction `closed` and without an exception. Mutant: without
    the snapshot's `object_ref()`/`object_unref()` the child stops on
    ASan heap-use-after-free (`object_dynamic_cast_assert` from the
    loop).
  - **Refcount check.** `test_hook_close` no longer uses
    `sys.getrefcount()`: `_RegHookBinding` is weakly referenceable,
    and the child checks that `hkun`'s binding is still the referent of
    its weak reference after the close while the child holds it (a
    second drop of the device's reference would have freed it), then
    that it is freed once the child lets go (no reference leaked).
    Mutant: `close_all` calling `release` again for a block released
    before (with the opaque kept) fails the test, but by the child
    aborting (SEGV in the binding's dealloc when the child drops its
    reference to the already freed object), not by the assertion: once
    the reference is over-released the behaviour is undefined.
  - **Remaining limits.** The post-close state is observed through the
    helper, not after a real `Machine.close()`, after which no QEMU
    object may be used; it is the same C function and the same flags.
    The finalizer is an object in a hook's `state`, not a hook
    callable: callables are imported by path (`module:function`), so
    their module holds them and their finalizers never run at a
    release; the object is freed by the same chain (`_rh_release_with_gil`
    drops the runner, which drops its state). The test's finalizer drops
    the BQL mid-loop (`_drain_call_rcu()`); a finalizer that does not
    leaves the bus's RCU-deferred reference, so the snapshot is then
    not the last one. A finalizer that makes a guest access to a block
    the loop has not reached yet would run that block's hooks inside
    the close; that is neither tested nor specified.
- The x86_64-softmmu tree (no `CONFIG_REGISTER`) was not built for
  U266.
- The measurement is one host, a sanitizer/-O0 build, and a loaded
  machine; a release-build figure was not taken.

### U279 D40 B implementation (2026-12-20)

Implements the signed `qemu:D40` option B (section 2.5, OC8 amendment
in section 5). Pure Python; no C change.

- **IR types.** `SourceSelection` and `SourceMismatch` moved to
  `pyqemu/ir.py:517-567` (section 2.5, in `ir.__all__`) with the same
  fields, freezing and errors; `pyqemu.overrides` imports and re-exports
  the same class objects (`overrides.SourceSelection is
  ir.SourceSelection`). Their base is now the IR's private `_Frozen`
  mixin, not `FrozenValue` (same freezing).
- **Hook delete and cascade** (`pyqemu/overrides.py` module docstring;
  `_find_hook`, `_inside`, `_apply_one` at `:771-892`). Hook paths
  `DEVICE#HOOK_ID` and `#HOOK_ID`; `MergeEntry.cascade` (`:330`) marks
  cascaded hook entries; `apply_overrides` now also returns the edited
  `MachineIR.hooks`; supersession compares path and kind.
- **Per-register diagnostics** (`_Reg`, `register_rules`,
  `register_masks`, `unbound_hooks`, `RegisterDispatcher.diagnostics`,
  `_unmodelled`; `pyqemu/overrides.py:1180-1366,1511-1553`):
  `REG-UNMODELLED` per field/remainder, `REG-HOOK-UNBOUND` per dropped
  hook; `RegBlockDescriptor.diagnostics` (`pyqemu/regblock.py:190`);
  `descriptor` leaves unmodelled registers and their hooks out and
  still checks every register against the region size.
- **C block unchanged.** An omitted register is the D3 uncovered case
  of `pyqemu-regblock.c` (`prb_find` miss, `prb_uncovered`), which the
  dispatcher already models; `test_descriptor_mixed` checks that the
  descriptor of a mixed block equals the one of the block without the
  unmodelled registers and that the model's answers match. A
  descriptor with no register (every register unmodelled) gives
  `nregs == 0`, which `prb_spec_ok` accepts; the all-unmodelled machine
  path is covered by the `qemu:U24` tests (section 7, "U24/machine
  construction implementation").
- **Tests.** `tests/pyqemu/test_ir.py` (`test_source_selection`,
  `test_source_mismatch`; 24 tests), `tests/pyqemu/test_overrides.py`
  (`TestHookDelete`, `test_compat_reexport`, `test_non_native_rules`,
  `test_register_rules`, `test_field_masks_win`; 59 tests),
  `tests/pyqemu/test_regblock.py` (`test_descriptor_mixed`,
  `test_descriptor_errors`). Run standalone with
  `PYTHONPATH=.:python:python/wheels/qemu_qmp-0.0.6-py3-none-any.whl`:
  test_ir 24 OK, test_overrides 59 OK, test_svd 66 OK (skipped=6),
  test_regblock 4 pure-Python PASS with the machine scenarios skipped
  (no build tree in the worktree). Targeted mutants (no cascade, no
  ambiguous cascade, path-only supersession, unmodelled acting native,
  binding unmodelled hooks, unrecorded own hooks, field cascade too
  wide, size check on masks only, unfrozen selection value, no
  provenance fallback, a copied re-export, hook replace accepted,
  value on hook delete) each fail at least one test.
- **Settled by `qemu:D42` (`qemu:U282`); implemented by `qemu:U24`
  and `qemu:U283`.** `REG-UNMODELLED` stays warning-only per D3 (the
  section 2.7 exception for the D3 fallback); the construct layer
  surfaces `RegBlockDescriptor.diagnostics` (plan and construction
  diagnostics, warning only) and does not fail on them. The accepted
  layering point remains: `Machine.add_register_block` itself returns
  the device and does not attach the diagnostics (section 4.4).

### U278 D38 B implementation (2026-12-20)

Implements the signed `qemu:D38` option B (section 2.5 "Override target
grammar for machine wiring and memory", OC8 amendment in section 5).
Pure Python; no C change and no IR type change.

- **Code** (`pyqemu/overrides.py`): `_SECTIONS`, the per-kind
  `_MERGE_KEYS`/`_IDENTITY` entries and `_WIRING`; `_mlocate` and
  `_resolve_any` (machine and device readings in one pass, ambiguity
  across them); `_apply_machine` and `_merge_machine` (replace, merge,
  delete); the machine branch of `_add`; `_check_element` and
  `_check_wiring` (`SchemaError` when applied); `_check_refs` and
  `_chain` (references and cycles after the last override, over the
  elements and devices an override set, tracked per `(kind, id)`);
  `apply_overrides` returns the edited machine tuples.
- **Tests** (`tests/pyqemu/test_overrides.py`, `TestMachineTargets`, 16
  tests): paths and report entries per kind, per-kind allowlists and
  refusals, replace/rename, add/delete, unresolved and ambiguous
  targets (device/section collisions, dotted ids, duplicate ids),
  `SchemaError` per rule, `UnknownReferenceError` per reference with
  the order-independence and untouched-reference cases, container and
  clock cycles, device wiring (merge, and add/replace with a bus added
  later), the `#` reservation in machine-level ids, the `RegisterSchemaError` path through
  `pyqemu.regblock.descriptor`, interaction with device/register/hook
  overrides and supersession, immutability. Existing tests unchanged.
- **Settled by `qemu:D42` (`qemu:U284`); implemented by `qemu:U24`.**
  The error-class split in the implementation stands: override
  target/op/allowlist mistakes and anonymous-link/empty-id misuse are
  `OverrideError`; a value that produces invalid machine IR is
  `SchemaError`, even from an override (U284(1)). `DeviceNode.clock_out`
  value semantics are defined in section 2.2; U24 resolves and validates
  them at construction with `dev.clock_out(value)` (U284(2)). Importers
  assign deterministic stable ids to generated IRQ links; the normalized
  definition rejects an anonymous link (`SchemaError`), and an anonymous
  link stays override-refused (`OverrideError`) (U284(3)). `#` is
  reserved and rejected in every element id, including device, register
  and field ids; U24 implements that validation (U284(4)). The deferred
  alias rules (self-alias, `alias_of` cycles, an alias containing its
  own container) are implemented by U24 (validated in `prepare` before
  QEMU is touched).

### U24/machine construction implementation (2026-12-20)

Commit `baec23c3db` `pyqemu: construct machines from a machine IR`
implements `qemu:U24` with the folded `qemu:U283` diagnostics surfacing
and `qemu:U285` validation pass, following signed `qemu:D42` and
`qemu:D43`.

- **New module `pyqemu/construct.py`** (module docstring `:1-235`):
  `resolve_aliases` (`:348`), `validate_machine` (`:1232`),
  `ConstructionPlan` (`:1265`) and `prepare` (`:1404`) in pure Python
  before QEMU is touched; `ConstructContext` (`:1529`), `Construction`
  (`:1554`), `construct_from_ir` (`:1819`) and `IRBuilder` (`:1843`)
  for lowering inside `build(m)`. `Construction` carries the wrappers
  keyed by IR id (`devices`, `regions`, `clocks`, `clock_outputs`,
  `loaders`, `hook_results`) and the plan's `diagnostics`.
- **Lowering stages** (`construct_from_ir`): target and machine `props`
  check; construction hook import; clocks (`m.clock`, derived through
  `m._derived_clock`); non-alias memory (`add_ram`/`add_rom`/
  `add_container`, containers before contents); devices in dependency
  order (QOM through `Device`/`attach`, Python through
  `m.add_peripheral`, `svd_stub` through `m.add_register_block`,
  `unimp` through `Device("unimplemented-device")`), with buses realized
  through `provider.bus(local_name)` and controllers used as input-line
  metadata; aliases (memory nodes and a device's MMIO region 0);
  IRQ/GPIO links; firmware (ELF through the `loader` device; raw written
  once with `Memory.write_rom`, plus a `loader` device when `cpu` is
  set).
- **`pyqemu/board.py` private helpers** (public surfaces not yet
  decided): `_gpio_in` (`:425`), `_connect_gpio_out` (`:1214`),
  `_derived_clock` (`:1818`) and `_target` (`:1850`).
  **`pyqemu/qemu/_qemu.pyx` bindings**: `clock_set_mul_div` (`:1685`),
  `clock_set_source` (`:1707`), `qdev_connect_gpio_out_named` (`:1304`)
  and the `path` key of `sysbus_mmio_info` (`:1524`, used for
  `Region(m, path)` of a device region 0 alias).
- **`qemu:D42` rules implemented** (`pyqemu/overrides.py` and the
  validation pass): OC8 bad values stay `OverrideError`, D38 value
  errors are `SchemaError`; `#` is rejected in device, register
  (cluster path included), field, block and hook ids; a normalized
  anonymous `IRQLink` is `SchemaError` while override `add`/`replace`
  with an anonymous link stays `OverrideError`; `DeviceNode.clock_out`
  local names resolve to QOM output clock names with
  `dev.clock_out(value)`, and `ClockRef.output` names the local output
  defaulting to itself; the deferred alias rules (self-alias, `alias_of`
  cycle, an alias containing its own container/render cycle) are
  validated before QEMU.
- **`qemu:D43` rules implemented** (sections 2.2 and 2.5): a
  construct-phase hook has `mode="construct"` and one `construct(ctx)`
  call returning None/a Mapping/a `qom` `Device`; old construct modes
  and runtime `construct`/`merge` are `UnsupportedHookError`;
  `construct.prepare` restricts targets to `qom`/`python` non-CPU
  devices (`validate_hooks` stays the permissive U23 layer);
  `bus_address` has the explicit bus-kind table `i2c`/`i2c-bus` ->
  `address`, `ssi`/`SSI`/`spi` -> `cs`, uint8, `qom`-only, set through
  `Device.props` before attach/realize; provider buses require
  `local_name`.
- **`qemu:U283` diagnostics**: `prepare` adds each
  `RegBlockDescriptor.diagnostics` entry to
  `ConstructionPlan.diagnostics` and `Construction.diagnostics`;
  `construct_from_ir`
  writes every warning once (`warn=sys.stderr` by default) and never
  fails on them (warning-only per D3/`qemu:D42`). Accepted layering:
  `Machine.add_register_block` itself still returns the device and does
  not attach the diagnostics. The all-unmodelled block path
  (`descriptor.registers == ()`, `nregs == 0`) is covered by
  `tests/pyqemu/test_construct.py` and `construct_build.py`.
- **`qemu:U285` validation** (`prepare` before QEMU):
  `SchemaError` for ids/names/machine props/memory/bus/clock/device/
  firmware shape and ranges, provider bus missing `local_name`,
  unsupported `bus_address` bus kind/value, `props` colliding with the
  `bus_address` property, `unimp`/`svd_stub`/CPU port limits, raw
  firmware outside one RAM/ROM node or CPU+raw at address 0, and ELF
  `EI_CLASS`/`e_machine` mismatch or a target absent from `_ELF_TARGETS`;
  `DuplicateNameError` for repeated ids/names and `/machine` child
  collisions; `UnknownReferenceError` for dangling references,
  disabled devices and unknown named lines; `AddressOverlapError` for
  equal-priority overlaps; `RegisterSchemaError` for register/field
  widths, offsets, resets and ranges; `RegisterConflictError` for
  overlapping registers/fields; `NormalizeError` for leftover
  `dim`/`derived_from`; `UnsupportedHookError` for hook mode/target
  rules (Python `irq_out` is valid since `qemu:D45`: a non-int line, a
  `gpio` source or a line beyond the class's `IRQ_OUTPUTS` is
  `SchemaError`); `IRQ-UNCONNECTED` is a warning. An alias
  of a device's MMIO region 0 is checked against the target's resolved
  region size (the mapping's size, else the descriptor/peripheral
  region size; unknown at `prepare` time is `SchemaError`).
- **Residuals**: the DTS importer in `pyqemu/dts.py` landed as `qemu:U352`
  (E5 W2(b); D63 Option A, D73): `read_fdt` and `import_dtb` consume a
  cached `DtbArtifact` into partial `MachineIR` and apply alias
  mappers at import time; `resolve_aliases` in `pyqemu/construct.py`
  still does not apply mappers for hand-written IR and raises a single
  `ALIAS-MAPPER-UNUSED` warning per such device (its diagnostic text
  still says no DTS importer, follow-up `qemu:U365`); the imported IR
  remains partial (no qom_type/impl without alias, register maps, buses
  or views; GICv2 3-cell SPI/PPI only; address-only child reg ignored
  with a warning; `/chosen` -> `DirectBoot` only when `boot_kernel` is
  supplied, not lowering); `pyqemu.svd.expectations_from_dts` builds
  SVD cross-check expectations from the import (U354), while the
  construct/board `svd.cross_check` call with `svd_only` remains
  W4/W5; the construct hook protocol
  is documented (section 2.5) rather than being an open choice; ELF
  validation is fail-closed for targets absent from `_ELF_TARGETS`;
  raw firmware written by `write_rom` is not restored on reset; a raw
  image at address 0 with a CPU is refused; the U24 machine test
  firmware is generated as an ELF32 at test time plus a raw data image;
  no `aarch64` target matrix was run in the build tree; no full pyqemu
  suite was run in this documentation worktree (see evidence below).
- **Tests and evidence** (from `baec23c3db`): standalone
  `tests/pyqemu/test_construct.py` 19 PASS + 3 SKIP without
  `PYQEMU_PKGDIR`; meson `pyqemu-construct-arm-softmmu` 22/22 PASS;
  full meson `--suite pyqemu` 20 OK, 0 fail, 4 skipped (protobuf
  absent); standalone `test_overrides.py` 76 OK, `test_ir.py` 24 OK,
  `test_svd.py` OK; ASan/UBSan child 22 PASS with no sanitizer reports;
  checkpatch 0 errors and 1 expected `MAINTAINERS` warning.

### U25 fixtures and tests (2026-12-21)

`qemu:U25` added test coverage only; no production module or C binding
changed. The U22-U24 suites already covered most acceptance criteria,
so the work was an audit mapping each criterion to existing
tests/fixtures, plus the two malformed-fixture files the Pitfalls note
left to U25 (R15): `tests/pyqemu/data/svd/derived_cycle.svd` (peripherals
A and B derive from each other) and
`tests/pyqemu/data/svd/dim_overlap.svd` (a 2-byte stride for the 32-bit
`R%s` array), with `TestDim.test_stride_overlap_fixture`
(`tests/pyqemu/test_svd.py:740`) and
`TestDerive.test_cycle_fixture` (`tests/pyqemu/test_svd.py:838`). Both
assert the typed error and the fixture origin in `at`.

Criterion-to-test/fixture mapping:

- **(a) valid SVD**: `TestRich` (`test_svd.py:120`) over
  `data/svd/rich.svd` (device, peripherals, clusters, dim expansion,
  derived elements, fields/actions/enums, diagnostics, provenance);
  `TestProvenance`; `test_ir.py` value types;
  `test_regblock.py` `test_descriptor_absolute_address_blocks` parses
  `rich.svd`.
- **(b) malformed SVD**: fixtures `malformed.svd`
  (`test_malformed_xml`) and `missing_reset.svd`
  (`test_missing_reset_mask`), plus inline missing `resetValue`,
  out-of-range reset and invalid ranges in `TestSchemaErrors`;
  dialect gaps in `TestSchemaErrors`, `TestFieldsAndActions`, `TestDim`,
  `TestDerive`, `TestPeripherals` (gzip, width/unit/endian, unknown
  access/action tokens, writeConstraint, alternates, unknown elements
  as warnings, dim/derived/overlap errors); source mismatch and
  warnings in `TestCrossCheck` (`test_svd.py:965`) over `rich.svd`;
  provenance/hash in `TestProvenance`; added `derived_cycle.svd` and
  `dim_overlap.svd`.
- **(c) override precedence**: `test_overrides.py` `TestOverrideOps`
  (replace/merge/delete/add, allowlists, ambiguity),
  `TestOrderAndReport` (last-wins and report), `TestSourceSelection`
  (explicit DTS/SVD selection, OC8), `TestHookDelete` and
  `TestMachineTargets` (D40/D38 shapes), `TestDispatch`
  (override-generated register semantics); `test_construct.py`
  `test_overrides_split`, `test_plan` (overrides before validation and
  build) and `test_machine` (`wdt.CH[0].CFG` reset and `clocks.sysclk`
  overrides observed in the built machine).
- **(d) unknown peripheral/register access**: pre-QEMU references in
  `TestRich.test_peripherals`, `TestCrossCheck.test_svd_only_names`,
  `TestOverrideOps.test_unresolved_and_ambiguous`,
  `TestHookValidation.test_targets`, `test_regblock.py`
  `test_descriptor_errors`, `test_construct.py` `test_aliases`
  (`AliasLookupError`, `ALIAS-FALLBACK`) and `test_hook_rules`;
  runtime unmodelled read/warn in `TestDispatch.test_default_semantics`
  (hole `REG-UNCOVERED`), `TestDispatch.test_non_native_rules`
  (`REG-UNMODELLED`, read 0/write ignored), `test_regblock.py`
  `test_device`/`test_rate_limit` (C block uncovered warnings and
  stats), and `test_construct.py` `test_machine` (guest touches
  unmodelled `wdt.CNT` and the all-unmodelled `ghost` block, stats
  asserted).
- **(e) machine construction path**: `test_construct.py` pure-Python
  validation/prepare/plan tests and the `construct_build.py` machine in
  child processes (`test_machine`, `test_bad_clock_out`,
  `test_bus_address_machine`): ELF boot through the loader, clocks,
  IRQ/GPIO wiring, memory map, aliases, hooks, Python peripheral,
  SVD-backed block and PSCI power-off; `pyqemu-construct-arm-softmmu`
  in meson.

Verification (worktree `/media/2TB/mouse/qemu/qemu-wt-u25`, branch
`qemu/u25`, base `77a6335f53`; fresh ASan+UBSan arm-softmmu build
`/media/2TB/mouse/qemu/qemu-wt-u25-build`, configured like the sibling
trees and with `ninja` plus `ninja
pyqemu/qemu/_qemu_arm.cpython-314-x86_64-linux-gnu.so`):

- Standalone with `PYTHONPATH=.:python:python/wheels/qemu_qmp-0.0.6-py3-none-any.whl`:
  `test_ir.py` 24 OK; `test_overrides.py` 76 OK; `test_svd.py` 68 OK
  (skipped=6, STM32F405 env-gated); `test_construct.py` 19 PASS + 3
  SKIP (no `PYQEMU_PKGDIR`); `test_regblock.py` 4 PASS + 11 SKIP (no
  `PYQEMU_PKGDIR`).
- `./run meson test --no-rebuild pyqemu-svd pyqemu-overrides pyqemu-ir
  pyqemu-construct-arm-softmmu`: 4/4 OK.
- `./run meson test --no-rebuild --suite pyqemu`: 20 OK, 0 fail, 4
  skipped (protobuf runtime absent: `pyqemu-performance`, `pyqemu-link`,
  `pyqemu-link-net`, `pyqemu-lockstep`).
- `scripts/checkpatch.pl --no-signoff`: 0 errors, 1 expected
  `MAINTAINERS` warning for the two new fixtures under `tests/pyqemu`;
  `git diff --cached --check` clean.

Residual gaps: the acceptance wording says "pytest suite", but these
suites are unittest scripts and the meson `pyqemu` suite (the construct
and regblock scenarios use their own script runners), not pytest
modules. The six `TestSTM32F405` cases stay env-gated on
`PYQEMU_STM32F405_SVD` and were skipped. Unknown *unimplemented*
peripheral access is asserted to return 0 at ready (`test_machine`
reads the `misc` unimp region) but its `LOG_UNIMP` log line is not
asserted; the register-block uncovered warning path is asserted.

### U280 D41 C hook-state migration (2026-12-21)

Implements the signed `qemu:D41` option C for the `svd_stub` register
block: a Python hook declares serializable state that the block
migrates with its registers. The model combines a VMState extension
(a subsection of the U261 vmsd) with a capture/restore callback pair on
the U266 binding. Worktree `qemu-wt-u280`, branch `qemu/u280`, base
`51e3e970eb`.

- **Declaration** (`pyqemu/regblock.py:205`, module docstring "Hook-state
  migration"). `@migrate_state(key=type, ...)` on the hook callable,
  types `int` (any Python int, never a bool), `bool`, `str`, `bytes`; at
  least one key, no empty key. The decorator refuses a bad declaration
  (any value, hashable or not) with `TypeError`; a hand-set attribute
  of that kind is `UnsupportedHookError` at construction (both through
  `_decl_problem`, `:191`). The decorator sets an attribute on the
  callable; the IR `Hook` is unchanged (no schema change, no override
  change). The
  declaration is read when `RegisterHooks` imports the callables, before
  QEMU is touched (a bad one is `UnsupportedHookError`), and applies to
  every hook using the callable, each with its own state.
  `RegisterHooks.state_schema` (`:530`) is its canonical text: JSON
  `{hook id: {key: type name}}`, sorted keys, no spaces; None when no
  hook declares state.
- **Capture** (`RegisterHooks.capture_state`, `:545`). Canonical JSON
  `{hook id: {key: value}}` of every declared hook, with the declared
  keys present in its state (`bytes` as hex; ASCII only). A declared
  hook whose state has an undeclared key or a value of another type, or
  a result over `HOOK_STATE_MAX` (1 MiB), is `HookStateError` (a
  `ValueError`).
- **Restore** (`RegisterHooks.restore_state`, `:587`), all or nothing:
  the size is bounded (1 MiB); the JSON nesting depth is checked
  without recursion before decoding (`_depth_ok`, `:242`, a linear
  scan that skips strings and escapes; at most two levels, `{hook id:
  {key: scalar}}`, `:610`), because the load runs in the
  incoming-migration coroutine on a small coroutine stack where
  `json.loads`' recursion on a crafted deep blob overflowed the stack
  (an ASan abort of the destination at 100000 `[`, review round 1)
  before Python's recursion limit; then the bytes are decoded and
  checked (exactly the declared hook ids; declared keys; types; valid
  hex; no duplicate JSON key); only then does every hook get a fresh
  state, as at a reset, holding the restored keys of a declared hook.
  Any failure is
  `HookStateError` and the state is unchanged.
- **C transport** (`pyqemu/qemu/pyqemu-regblock.c`). The spec carries
  `hook_state`, the declaration text (`pyqemu-regblock.h`,
  `PyqemuRegBlockSpec.hook_state`; non-empty needs a hooked register,
  `:767`). `prb_fingerprint` appends `PRB_FP_HOOK_STATE_TAG`
  (`pyqemu-regblock hook-state v1`) and the text, length-prefixed,
  only when it is set (`:850`): the register count fixes where the
  register part ends, so the suffix is unambiguous, and every block
  without a declaration keeps its U261 fingerprint (`PRB_FP_TAG`
  unchanged). The subsection `prb_hs_vmstate`
  (`pyqemu-regblock/hook-state`, version 1, `:1389`; `.needed` only for
  a declaring block) follows the register arrays, so the fingerprint is
  checked and the registers are loaded first. Its one field is a custom
  `VMStateInfo`: `prb_hs_save` (`:1298`) calls
  `PyqemuRegHookOps.save_state` and writes a 32-bit big-endian length
  and the bytes; `prb_hs_load` (`:1335`) reads the length, refuses one
  over `PRB_HS_MAX` (1 MiB) before allocating, reads the bytes and calls
  `load_state`. Binding a declaring block requires both callbacks
  (`:1063`). The main vmsd's `pre_load_errp`/`post_load_errp`
  (`prb_pre_load` `:1407`, `prb_post_load` `:1415`) fail the load of a
  declaring block whose section carried no subsection (only a damaged
  or crafted stream: the fingerprint proves both sides declare state),
  so such a load cannot succeed with fresh hooks.
- **Boundary** (`pyqemu/qemu/_qemu.pyx`, `_RegHookBinding._save_state`
  `:3231`, `_load_state` `:3260`, trampolines `_rh_save_state_cb`
  `:3321`, `_rh_load_state_cb` `:3334`). `noexcept with gil`; the BQL
  is checked first (without it: an error, no Python); bracketed by
  `pyqemu_pp_enter/leave` (no wrapper call from the runner);
  `BaseException` is caught and its `Type: message` goes into the
  migration's `Error **` via `pyqemu_board_error`. Accounting: a save
  or load whose runner call failed counts in
  `_RegHookBinding.state_errors` (`:3193`), not in `.errors` (which
  stays the per-access count), and sets `.last_error`; it writes nothing
  to stderr (the migration reports it). Failures the C side detects
  without calling the runner (released binding, size, truncation,
  missing subsection) count nowhere but the migration error. Save: the runner's
  `capture_state()` must return `bytes`, copied into a `g_malloc()`
  buffer that the device owns and frees; load: the device's buffer is
  borrowed for the call and copied into a `bytes`. Lock order BQL, GIL
  as for every hook (the save runs on the migration thread with the BQL;
  the load in the incoming coroutine on the main loop thread; the
  building thread released the GIL in `_run_main_loop`).
  `_regblock_configure(..., hook_state=None)` (`:3033`) and
  `Machine.add_register_block` pass `RegisterHooks.state_schema`.
- **Failure rule.** A capture failure (bad state, a runner that raises
  or returns no `bytes`, a binding released by `Machine.close()`,
  over 1 MiB) fails the save: `pyqemu-regblock <dev> (block <name>):
  the hook state is not saved: <Type>: <message>`; the source keeps
  running and its state is untouched. A restore failure fails the
  incoming migration: `... the incoming hook state is not restored:
  ...`, or `... of <n> bytes exceeds 1048576 bytes; not loaded`, or
  `... is truncated`, or `... has no hook state although the
  descriptor declares one; not loaded`. The hooks' state is unchanged,
  but the block's registers (and earlier sections) are loaded already,
  as for any
  failed incoming migration (U261). A destination with another
  declaration refuses the stream at the fingerprint, before anything of
  that block is loaded.
- **Not migrated.** The state of a hook whose callable declares nothing
  is fresh on the destination, as after a device reset (U266 reset rule;
  the incoming machine was reset before the load). The runner's and
  the binding's failure counters are host-side diagnostics.
- **Compatibility.** The stream and fingerprint of every block without
  a declaration (unhooked, or hooked with undeclared hooks) are
  unchanged: U261/U266 streams load as before. A block with a
  declaration has a new fingerprint, so a stream from a build or a
  machine without that exact declaration is refused, by design (as any
  descriptor change, U261 residuals). The hook-state encoding is
  versioned by the subsection version (1) and the fingerprint tag.
- **D1.** No new global: the declaration flag is per device, the
  runner owns the state; the only static is the immutable `_rh_ops`
  table, which gained two entries.

Tests (`tests/pyqemu/test_regblock.py`, meson
`pyqemu-regblock-arm-softmmu`; blocks and hooks in
`tests/pyqemu/regblock_build.py`, `HM_*`, `hook_mig_*`):

- `test_hook_state_model` (pure Python, also standalone): decorator
  refusals, a bad declaration refused at construction, the exact
  `state_schema`, no-declaration runners refuse capture/restore, a
  roundtrip with a 70-bit int, a non-ASCII str and bytes, undeclared
  hook state reset by the restore, six capture failures, the 1 MiB
  bound, unhashable/empty-key declarations (decorator `TypeError`,
  hand-set `UnsupportedHookError`), and 20 malformed restores each
  failing with `HookStateError` and leaving the state unchanged (not
  bytes, non-ASCII, not JSON, wrong ids, duplicate keys, wrong types,
  bad hex, a list value, 100000 `[` and 1000000 `{` refused by the depth
  check, oversize).
- `test_hook_state_migration` (QMP, one child per machine, as U261):
  the source block `hm` (a replace hook counting reads, an observe hook
  with state of all four types, an undeclared observe hook, a hook that
  can break its declaration, a plain register) and `hmu` (hooked, no
  declaration) are driven by guest accesses, then `migrate`d to a file.
  The stream holds `hm`'s fingerprint with the suffix (computed in the
  test from the documented input), `hmu`'s U261 fingerprint, the
  subsection id once, and the canonical blob after its length. The
  `-incoming defer` destination completes, ends `paused`, and has the
  source's registers and declared hook state, undeclared state fresh,
  no hook phase run by the load; then the hooks dispatch on (`CNT`
  reads 4, `SH` appends to the restored bytes). Failures, each a
  `failed` migration with the message and a child that exits cleanly:
  another declaration (refused at the fingerprint, block at reset);
  patched streams with a wrongly typed value, a 0x7fffffff length,
  another hook id, a 100000-deep `[` blob (fails cleanly, no stack
  overflow), a stream cut inside the hook state, and a section whose
  subsection was removed with the fingerprint kept; in each the hooks'
  state stays fresh and the block's registers are the source's (loaded
  before the subsection: the residual below is asserted), and
  `state_errors` is 1 only where the runner failed; a restore that
  raises `KeyboardInterrupt` (caught at the boundary, `last_error`
  set); sources whose capture meets a float in an `int` key, a runner
  returning `str`, a runner raising `KeyboardInterrupt`, and a binding
  released by `_regblock_close_all()` (the source keeps working).
- `test_device` additionally: `_regblock_configure` with a hook-state
  declaration but no hooked register is refused by the device
  (`needs a hooked register`), an empty or non-str `hook_state` by the
  binding (`ValueError`/`TypeError`).
- `test_migration` (U261) additionally checks that the unhooked blocks'
  fingerprints equal the documented U261 input and that the stream has
  no hook-state subsection.

Verification, fresh ASan+UBSan arm-softmmu tree
`/media/2TB/mouse/qemu/qemu-wt-u280-build` (configured as the U25 tree:
`CYTHON=.../pxdgen-venv/bin/cython configure --target-list=arm-softmmu
--enable-debug --enable-asan --enable-ubsan --enable-python-bindings
--enable-pxdgen --disable-docs --pxdgen-libclang=... --pxdgen-program=...`;
dtc/keycodemapdb/berkeley-* subprojects copied from `qemu-wt-u25`), meson
test environment (`LD_PRELOAD=libasan.so`, `abort_on_error=1`,
`halt_on_error=1`); every child's stderr is checked for sanitizer
reports:

| Command | Result |
|---|---|
| `ninja pyqemu-arm-softmmu qemu-system-arm` | rc 0, no compiler warnings |
| `./run meson test --no-rebuild pyqemu-regblock-arm-softmmu` | 1 OK; 17/17 test functions PASS |
| `./run meson test --no-rebuild --suite pyqemu` | 20 OK, 0 Fail, 4 Skipped (performance, lockstep, link, link-net: no protobuf runtime) |
| standalone `test_regblock.py` (no `PYQEMU_PKGDIR`) | 5 PASS, 12 SKIP |
| standalone `test_overrides.py` / `test_ir.py` / `test_construct.py` | 76 OK / 24 OK / 19 PASS + 3 SKIP |
| `scripts/checkpatch.pl --no-signoff <staged diff>` | 0 errors, 0 warnings |
| `git diff --cached --check` | clean |

Mutants, each built and run with the `pyqemu-regblock-arm-softmmu`
command, then reverted:

| Mutant | Failing tests |
|---|---|
| `prb_hs_needed()` always false (no subsection) | `test_hook_state_migration` |
| the declaration left out of the fingerprint | `test_hook_state_migration` |
| `restore_state` commits a hook's state before checking it | `test_hook_state_migration`, `test_hook_state_model` |
| no depth check before `json.loads` (review round 1) | `test_hook_state_migration` (the 100000-deep destination dies: `ConnectionResetError` on its QMP socket) |

Deep-nesting probe (review round 1), the ASan tree with the meson
environment, a script that builds a source stream and destinations
with N `[` as the hook-state blob: with the fix, N = 5000, 100000 and
1000000 each end `failed` with `HookStateError: hm: the hook state
nests deeper than its two levels`, the destination exits 0 and no
sanitizer report; with the depth check removed, N = 5000 fails cleanly
(`JSONDecodeError`) and N = 100000 kills the destination
(`ConnectionResetError`).

Residuals:

- **Undeclared state is not refused.** A hook that keeps state without
  a declaration still starts fresh on the destination (opt-in model, as
  "let a hook declare" reads). A strict mode (fail the save when an
  undeclared hook's state is not empty) is possible; it would make
  existing hooked blocks with stateful undeclared hooks unmigratable, so
  it is a user decision, not taken.
- The registers of a block are loaded before its hook state; a failed
  hook-state load leaves them loaded (the migration failed; the
  destination must not be run). Asserted by the tests.
- The refusal of a binding without `save_state`/`load_state` for a
  declaring block (`pyqemu_regblock_bind_hooks`, `:1063`) is not
  exercised: the only binder, `_rh_ops`, always has both.
- No savevm/loadvm through HMP (needs a snapshot-capable disk); the
  QMP `file:` migration covers the same vmsd save/load code.
- The hook state of a running vCPU-thread access is not interleaved
  with the save: the save runs with the BQL held and the vCPUs stopped;
  a hook mid-access cannot be captured (`hook_cur` is NULL then).
- Only arm-softmmu was built; the x86_64 tree (no `CONFIG_REGISTER`)
  was not.

### U352 E5 W2(b) DTS importer and cached DTB reuse (2026-12-24)

Implements D63 Option A and D73: `pyqemu/dts.py` (stdlib FDT reader
`read_fdt` plus `import_dtb(DtbArtifact, aliases) -> DtsImport`) and
`tests/pyqemu/test_dts.py` (new `pyqemu-dts` test).  The importer reads
the cached `DtbArtifact` bytes and carries its base-DTS provenance into
IR `sources`/element provenance; it never compiles or re-reads DTS.
Partial `MachineIR` coverage: cpus, memory, reserved-memory and
`/memreserve/` overlays (base 4096-alignment checked, any positive
size since U411; reserved entries with an unaligned base skipped with
`DTS-RESERVED-UNALIGNED`), `reg` translation
through ancestor `ranges` and `#address-cells`/`#size-cells` (zero-cell
ranges rejected; address-only I2C/SPI/MDIO child `reg` ignored with
`DTS-REG-ADDRESS-ONLY`), GICv2-family 3-cell SPI/PPI decoding
(`DtsImport.interrupts`; alias `IRQMapper` -> `IRQLink` plus matching
`IRQOutput`; disabled interrupt controllers skipped with
`DTS-IRQ-CONTROLLER-DISABLED`), fixed clocks and clock phandles
(`ClockNode`/`ClockRef`, alias `ClockMapper`; disabled providers skipped
with `DTS-CLOCK-DISABLED`, never a live clock or dangling ref),
`status`/`secure-status` filtering (disabled skipped, secure-only with
`DTS-SECURE-ONLY`), alias `MMIOMapper` application and `/chosen` ->
`BootSpec`/`DirectBoot` only when `boot_kernel` is supplied (else
`DTS-BOOT-KERNEL-MISSING` and `machine.boot` is None; enabled `/psci`
`smc`/`hvc`/`disabled` copied, unknown method warns
`DTS-PSCI-METHOD`).  The FDT reader has an explicit 64-level depth cap
(`MAX_FDT_DEPTH`, checked by `read_fdt` and `_visit`), rejects
duplicate sibling nodes and phandle 0/0xffffffff, and raises
`DtsCompileError` instead of RecursionError/ZeroDivisionError.  Error class policy: only alias `IRQMapper.controller`
disagreement is `ImportMismatchError`; malformed/unsupported mapper
expressions and missing properties are `DtsCompileError`; base/size
disagreement is `svd.cross_check`'s `ImportMismatchError` (3.2).
`DecodedInterrupt.number` stays in the binding/SVD SPACE (SPI index,
STM32MP1 USART1 = 37) while `irq_id` is the architectural GIC id.
`DtsImport` also exposes `node_map`, `regs`, `interrupts` and typed
diagnostics.  The FDT reader accepts dtc/libfdt suffix-shared property
name offsets; only duplicate sibling nodes are rejected.  Effective
(ancestor-inclusive) status gates clock and interrupt references, and
CPU `clocks` emits `DTS-CPU-CLOCK` without touching `clock_in`.
Tests (34: 33 pass, 1 skipped without system dtc/cpp, D73) use a
synthetic stdlib DTB writer, stub `cpp`/`dtc` for cached `compile_dtb`
reuse, `validate_machine` regression, disabled-provider(cell validation)/ancestor, non-/cpus CPU, CPU
clocks, GICv3/generic-GIC rejection, bus-child/depth(exact cap)/duplicate/
zero-cell/alignment/phandle/suffix-nameoff regressions, bare numeric and
string alias props and SVD cross-check wiring against
`pyqemu/svd.py:cross_check`; the system-dtc compile case uses meson
`find_program('dtc', required: false)` and skips when absent.  Verified
by the worktree's build tree (`./run meson test pyqemu-dts
pyqemu-catalogue pyqemu-ir`, 3/3 OK), direct `test_dts.py` (34 tests, 1
skipped), and `git diff --cached --check` clean; checkpatch skipped
(Python/doc-only).  Residuals for
store findings: the runtime `ALIAS-MAPPER-UNUSED` diagnostic text at
`pyqemu/construct.py:481` still says no DTS importer (the U353
docstring fixes landed at base `a2c47b1fb1`; tracked as follow-up
`qemu:U365`), and `_alias_table` was duplicated from `construct.py`
(not imported to keep the importer independent); the duplication is
removed in `qemu:U355` by sharing `pyqemu.ir._alias_table`, and the
importer stays stdlib/IR-only.  The
production SVD cross-check expectation builder landed in `qemu:U354`:
`pyqemu.svd.expectations_from_dts` derives `PeripheralExpectation`s
from the alias-applied `MMIOMapping` (lowest sysbus region, else first
decoded DTS `reg`) and `IRQExpectation`s from the decoded interrupts,
and `tests/pyqemu/test_dts.py` uses it (no test-local builder).  A
container-relative `MMIOMapping` is refused with `ValueError` (no
absolute base before construct/override memory resolution).  Wiring
the imported DTS regs/interrupts into `svd.cross_check` from
construct/board lowering with the board `svd_only` flag (and the
SVD-side controller id) remains E5 W4/W5; `prepare` has no DTS
integration yet.

### U349 E5 W2(a) STM32MP1 IR views, links, CPU source, boot and shared memory (2026-12-24)

Implements the IR-schema and pure-Python parts of D65, D66, D68, D69 and
D70 (W2 default). No C, no `pyqemu/board.py` and no runtime lowering for
schema-only sections.

- **Code** (`pyqemu/ir.py`): `ViewNode`, `SharedRAM`, `LinkRef`,
  `DirectBoot`, `BootSpec`; `MachineIR.views`, `.shared_memory`, `.boot`;
  `DeviceNode.links`; `FirmwareImage.view`/`.offset`/
  `.load_address_offset`; `_link_ref` sugar helper.
- **Construct** (`pyqemu/construct.py`): `_normalize_links`; view and
  shared-memory validation; containers may name views; aliases may name
  shared memory; device link validation (one-field `LinkRef`, target
  existence, non-CPU device target, qom-only, no self/props conflict);
  link target devices and alias-of-device chains in the topological
  order (an alias of a device region is built on demand before a link
  that names it); flatview-based firmware range validation (per-range
  priority rendering with transparent containers/aliases, view base and
  device MMIO leaves, view/base ancestry); CPU-source `kind="gpio"`
  lines bounded to int32 and lowered through `CPU._connect_gpio_out`
  with build-time `IndexError`/`OverflowError` -> `SchemaError`;
  `FirmwareImage` view/D68 field validation; `BootSpec`/`DirectBoot`
  validation; views lowered with `Machine.add_view`; link props passed
  to `Device(...)`/`Machine.add_cpu(...)`; explicit
  `NotImplementedError` for schema-only lowering (`shared_memory`,
  `boot`, firmware `view`/`offset`/`load_address_offset`, view
  `base_priority != -1`).
- **Overrides** (`pyqemu/overrides.py`): `views`/`shared_memory`
  machine targets and `boot` singleton target (add/replace/merge/delete
  and report entries), `DeviceNode.links` merge/delete-by-None and
  reference checks (including non-CPU device targets), new allowlists,
  container-view and alias-shared references, boot shape/reference
  checks matching `construct.check_boot` (direct `entry_cpu`, non-empty
  `initrd`/`dtb`, firmware image raw/elf constraints, CPU roles), boot
  and image provenance stamped on add/replace/merge, link sugar
  normalization.
- **Tests** (`tests/pyqemu/test_ir.py`, `test_construct.py`,
  `test_overrides.py`): new value types/fields; views containers and
  overlaps; link sugar, one-field/target/order tests; CPU-source gpio
  numeric and named lowering and bad-line child; CPU device-link
  rejection; out-of-range CPU gpio line; flatview firmware range tests
  (lower-priority view child in a system hole, empty/partial container
  transparency, small overlay over large RAM, container sibling
  priority, device MMIO shadowing in system and view, positive
  unshadowed cases, container/alias ancestry, nested alias chain
  offsets and holes) and raw system loading child; prepare re-check of
  firmware shadowing with resolved Python/svd_stub MMIO sizes;
  device-alias link build ordering child;
  device-link and MMIOMapping-in-view lowering child; boot and
  shared-memory schema validation; boot override shape and provenance
  tests; unsupported build checks; override merge/delete/validation for
  the new sections, `boot` and `links`.
- **Verified** in `/media/2TB/mouse/qemu/qemu-wt-u349-build` (ASan+UBSan
  arm-softmmu recipe): `ninja pyqemu-arm-softmmu` OK; `./run meson test
  pyqemu-ir pyqemu-construct pyqemu-overrides pyqemu-construct-arm-softmmu`
  4/4 OK.

### U446 W5 SoC/board/script layering and unified firmware loading (2026-12-29)

Implements D79 (with D68, D69, D81, D84, D86). The user signed the
names and semantics below on 2026-12-29.

- **SoC layer** (`pyqemu/machines/stm32mp157.py`, new): the STM32MP157
  chip moved out of the DK2 file unchanged (CPUs, GIC, memories, DDR
  window, TZC-400, ETZPC and the 81 DECPROT gates (80 since D90, GPIOZ
  secured by its own `SECCFGR`), Python/C peripherals,
  ready/secure/direct-boot overrides, `boot_handoff`). The SoC
  constructor is `soc_ir(svd, *, name, ddr_size, compatible=
  ('st,stm32mp157',), description=..., strict_gates=True, hse_hz,
  lse_hz, lsi_hz, cntfrq_hz, uarts=None, sdmmc=None) -> MachineIR`
  (``qemu:U455`` later added ``card_detect=None``: SD/MMC host SVD name
  -> `GpioPin(port, pin, active_low=False)`, the host's
  ``card_inserted`` output linked to that pin, inverted when active
  low, the port then `stm32mp1-gpio`; see `stm32mp1-bringup.md`):
  ``uarts`` maps a U(S)ART SVD name to a chardev id or None (that UART
  is `stm32l4x5-uart`), ``sdmmc`` maps an SD/MMC host SVD name to an
  `SdSlot(drive, card=None, bus=None)` (card id default ``<host
  id>-card``, bus ``<host id>-sd``) or None (that host is
  `stm32mp1-sdmmc`); every other block stays an SVD stub. With
  ``strict_gates`` a ``uarts``/``sdmmc`` name the SVD lacks is
  `SchemaError` (checked after the DECPROT check, so a subset SVD still
  fails on its gates first); without it the name is not modelled.
  `direct_boot_overrides(ir, direct, *, before=(), rcc_bdcr=
  DIRECT_RCC_BDCR, rcc_hook=None)` takes the board's ``RCC_BDCR`` and
  hook path; the hook function is `direct_rcc_construct`. SoC IR
  provenance is `Provenance('ir'|'override', 'stm32mp157',
  'pyqemu/machines/stm32mp157.py[:what]')`.
- **Board layer** (`pyqemu/machines/stm32mp157c_dk2.py`): `machine_ir`
  is `soc_ir` with the DK2 choices (name/compatible, 512 MiB DDR, HSE
  24 MHz/LSE 32.768 kHz, ``uarts={'USART4': console}``, ``sdmmc=
  {'SDMMC1': SdSlot(sdcard, card='sdcard', bus='sdmmc1-sd')}``); the
  prepared IR is identical to the pre-U446 one except provenance
  (checked over the synthetic and pinned SVDs, every variant; the RCC
  hook path stays `pyqemu.machines.stm32mp157c_dk2:_direct_rcc_construct`).
  `prepare_machine`, `generate_sdcard` and `direct_boot_overrides` (DK2
  wrapper: `DIRECT_RCC_BDCR` and that hook path, so a test can still
  patch it) keep their signatures; `build` keeps its parameters and
  gains a trailing ``firmware=None``; every SoC name is re-exported
  (`dk2.MEMORY is soc.MEMORY`). New: `construct(m, *, can, direct,
  console, sdcard, firmware, svd, cache, dtbs, **kw) -> Dk2Board` (the
  board constructor in the hook; `build` calls it), `Dk2Board`
  (`secure`, `nonsecure`, `system`, `sdcard`, `console`), `COMPATIBLE`,
  `SDCARD_CARD` (moved from the SoC to the board), `SDCARD_TARGET`,
  `VIEW_TARGETS`.
  `tests/pyqemu/stm32mp157c_gate_bench.py` ``memgates`` now patches the
  SoC module's `PORT_MEMORY` (where `secure_overrides` reads it).
- **Loading API** (`pyqemu/firmware.py`, new, pure Python): one
  ``load(path, *, format, address=None, offset=0, size=None,
  load_address_offset=0, partition=None) -> Loaded(target, kind,
  format, path, low, high, size, entry)`` on every `FirmwareTarget`;
  `MemoryTarget` (``kind='memory'``) is `Machine.load` into a view (hook
  only, reset reload; refuses ``partition``); `MediaTarget`
  (``kind='media'``) writes a raw file range through `Drive.write` at a
  byte address or into a GPT partition (`partitions()` reads the primary
  GPT, CRCs checked) and refuses ELF/``load_address_offset``; an
  embedded-flash target is a `FirmwareTarget` subclass with
  ``kind='flash'`` (contract only, none implemented). `Board(name,
  construction, *, targets, chardevs, supports_direct)` gives `mode`
  (``'direct'`` iff the plan has a direct boot), `direct_boot`,
  `targets`, `target(name)`, `devices`, `chardevs`, `load(target, path,
  ...)` and `load_all(FirmwareLoad...)`; `FirmwareLoad` is the
  JSON-able spec (``from_value`` takes a mapping). Direct boot stays the
  D69 IR path; there is no `BootSpec(mode='firmware')` lowering.
- **Tests**: `tests/pyqemu/test_board_firmware.py` (meson
  `pyqemu-board-firmware`, `pyqemu-board-firmware-arm-softmmu`).

### U460/U461/U469 W5 boot-chain S1-S3: mask-ROM target, DK2 boot context and SoC I2C map (2026-12-29/30)

Implements D87 D2(a), D5(a), D6, D7(a) and D8(a) for the W5 STM32MP1
boot chain (`qemu:U460` `b15c2fb94f`, `qemu:U461` `e8f003189f`,
`qemu:U469` `0a9ec78be3`). The normalized machine IR schema is
unchanged: the mask-ROM target is a board load target and the I2C map is
a SoC constructor argument, not a new IR field (no `BootSpec` change).

**Mask-ROM load target** (`pyqemu/firmware.py`, pure Python; D87 D6,
`qemu:U460`):

- `MaskRomTarget` has ``kind`` ``'mask-rom'``
  (`pyqemu/firmware.py:487`) and takes a target name and a SoC loader;
  the loader must have a non-empty ``formats`` tuple of non-empty str
  and a callable ``handoff`` (TypeError otherwise), exposed as
  `MaskRomTarget.formats`.
- `MaskRomLoader` (`pyqemu/firmware.py:468`) is the SoC half:
  ``formats`` and `handoff(data, *, format, path) -> MaskRomHandoff`;
  it raises before any write for an image it refuses and holds the
  machine's wrappers only (no module state). `MaskRomHandoff(format,
  ranges, entry)` (`pyqemu/firmware.py:456`) carries the format, the
  guest address ``ranges`` (non-empty ``(low, high)`` pairs, e.g. ROM
  stub, image and BootAPIContext) and the image entry point.
- `MaskRomTarget.load(path, *, format, address=None, offset=0, size=None,
  load_address_offset=0, partition=None)` (`pyqemu/firmware.py:517`)
  checks before the loader runs: TypeError for a wrong argument type;
  ValueError for a ``format`` the loader does not take, an ``address``,
  a ``partition``, a ``load_address_offset``, a negative ``offset``, or
  an empty/out-of-file byte range; OSError for the file. ``offset`` and
  ``size`` select the image bytes inside a larger file; the image format
  places the image, not the caller.
- Writes are one-shot secure-view debug writes and are not reloaded at a
  system reset (D87 D5(a)); a later load is not refused (same debug
  write into a machine that may be running; no CPU is reset). The STM32
  adapter is meant for the construction hook.
- `Loaded` (`pyqemu/firmware.py:105`) for a mask-ROM target:
  ``low`` and ``high`` span every range the loader wrote, gaps
  included (not one contiguous written block, e.g. stub at 0 and image
  near the top of SYSRAM); ``size`` is the sum of the bytes written;
  ``entry`` is the image entry point; ``kind`` is ``'mask-rom'`` and
  ``path`` is absolute.
- Board integration: `FirmwareLoad(target='rom', format='stm32-v1',
  path=...)` or `Dk2Board.load('rom', ...)` (`Board.load` /
  `load_all`) reaches the target; `Dk2Board.rom` property
  (`pyqemu/machines/stm32mp157c_dk2.py:299`) is `ROM_TARGET = 'rom'`
  (`stm32mp157c_dk2.py:184`), built as `MaskRomTarget('rom',
  Stm32Mp15MaskRom(m, construction, context=BOOT_CONTEXT))`
  (`stm32mp157c_dk2.py:445-447`).
- Another SoC reuses the generic target with its own `MaskRomLoader`
  adapter: the pure-Python STM32MP15 pieces live in
  `pyqemu/machines/stm32mp1_boot.py` (STM32 v1 parser
  `stm32_image_v1`/`read_stm32_v1_image`, stub patch `patch_rom_stub`,
  `boot_api_context`, `default_stub_path`/`load_stub_blob`,
  `handoff_boot`), and the adapter `Stm32Mp15MaskRom`
  (`MASK_ROM_FORMAT = 'stm32-v1'`, `pyqemu/machines/stm32mp157.py:1755`,
  `:1758`) lives in the SoC file, owns the ``secure`` view choice and
  calls `boot_handoff`. `stm32mp1_boot` does not import
  `pyqemu.firmware`. Its `MaskRomHandoff` ranges are the stub at
  `ROM_STUB_ADDRESS`, the BootAPIContext and the image (header and
  payload); the stub blob is read at the handoff, so a board without the
  built stub can still be constructed.
- `BOOT_CONTEXT` (`pyqemu/machines/stm32mp157c_dk2.py:180`) is the
  DK2's `boot_api_context(boot_interface_selected=1 (SD),
  boot_interface_instance=1 (SDMMC1))` with the SoC defaults otherwise
  (eMMC/instance 2); the SoC default `boot_api_context` and
  `boot_handoff` behaviour stay unchanged (D87 D2(a)).
  `auth_status=0x7CFDD351` (D74/G2) is kept for the unsigned FSBL and
  for signed images assumed valid (D87 D3; no ROM signature verification,
  debt `qemu:U464`). `stm32mp157.boot_handoff(..., context=)`
  (`stm32mp157.py:1734`) passes a board context through.
- `BOOT_PLACEHOLDERS` (`pyqemu/machines/stm32mp157.py:673`) names the
  pinned SD/GPT boot chain: `rom_stub` at address 0, `fsbl` in GPT
  partitions `fsbl1`/`fsbl2` (handed over by the mask-ROM target; the
  image is not read from the card), and `fip` in GPT `fip-a`, found by
  the FWU metadata bank UUID.
- Stub build default (D87 D7(a), `qemu:U460`):
  `have_stm32mp1_rom_stub` is true when `llvm-mc` and `llvm-objcopy`
  are found; both custom targets in `pyqemu/machines/meson.build:28,34`
  use ``build_by_default: have_stm32mp1_rom_stub`` and the alias
  `pyqemu-stm32mp1-rom-stub` builds the blob alone. Without the tools
  the blob target is disabled and tests needing it skip;
  `PYQEMU_STM32MP1_ROM_STUB` or an explicit `stub_path` overrides the
  default lookup.
- Ready-list extension (`qemu:U469`): `ready_overrides()`
  (`pyqemu/machines/stm32mp157.py:1420`) adds DDRPHYC `ZQ0SR0 =
  0x8000014A` (`:1431`; ZDONE bit 31 set, ZERR bit 30 clear, pinned
  SVD reset `0x14A` at offset `0x188`). Pinned BL2
  `stm32mp1_ddrphy_init` reads it at `0x5A004188`; without it BL2
  panicked at `0x2ffecb21` (`qemu:U468`). This extends D74 3(a); no
  signed D74 value changed.

**Generic SoC `i2c` map** (`pyqemu/machines/stm32mp157.py`; D87 D8(a),
`qemu:U461`):

- `I2cDevice(qom_type, address, id=None)` (`stm32mp157.py:811`) is a
  frozen dataclass: `qom_type` the QOM type of an I2C slave,
  `address` the 7-bit address in `I2C_ADDRESSES` (`0x08..0x77`),
  default id `<controller id>-<qom_type>` (e.g. `i2c4-stpmic1`).
- The map shape is `i2c={'I2C4': (I2cDevice('stpmic1', 0x33),)}`, a
  mapping of SVD I2C peripheral name to a sequence of `I2cDevice` (or
  None/`()` for a controller with no device). It is accepted by
  `soc_ir(..., i2c=None)`, `machine_ir(..., i2c=BOARD_I2C)` and
  `prepare_machine(..., i2c=BOARD_I2C)`; `None` or `{}` leaves every I2C
  controller an SVD stub. DK2 constants:
  `PMIC_I2C = 'I2C4'`, `PMIC = I2cDevice('stpmic1', 0x33)`,
  `PMIC_ID = 'i2c4-stpmic1'`, `PMIC_BUS = 'i2c4-i2c'`, `BOARD_I2C` an
  immutable mapping `{I2C4: (PMIC,)}`
  (`pyqemu/machines/stm32mp157c_dk2.py:171-177`), default `i2c`.
- `i2c_node(periph, gic, spis, *, devices=(), bus=None)`
  (`stm32mp157.py:1321`) lowers a named controller in place of its SVD
  block: C `I2C_TYPE = 'stm32-i2c-v2'` at the SVD base with
  `I2C_MMIO_SIZE = 0x400`; one IRQ output `irq` wired to the GIC SPI of
  the SVD interrupt `<NAME>_EVT` (`I2C_IRQ = 'EVT'`; I2C4 = SPI 95); the
  `<NAME>_ERR` SPI (I2C4 = 96) stays unwired as debt `qemu:U465`
  (firmware polls); with devices, an `i2c-bus` `BusNode` (id
  `<controller id>-i2c` by default, `local_name = I2C_BUS = 'i2c'`,
  provider the controller) and per `I2cDevice` a QOM `DeviceNode` on
  that bus with `bus_address` = its 7-bit address (lowered as the I2C
  slave `address` property). The DECPROT gate is kept: the device id is
  unchanged and `secure_overrides` covers the same gate window as the
  SVD stub before it (DK2 I2C4: DECPROT 5, reset-secure).
- Errors: TypeError for malformed maps/`I2cDevice` fields (a `str`,
  bytes, mapping or `I2cDevice` in place of the sequence, wrong address
  or id types); ValueError for two `I2cDevice` at one address of a bus;
  `SchemaError` for a missing `<NAME>_EVT` SVD interrupt or an SPI
  outside the GIC SPI range, for an I2C name the SVD lacks when
  `strict_gates` is true (otherwise not modelled), for a peripheral
  named by two of `uarts`/`sdmmc`/`i2c`/`card_detect` ports, and for two
  devices of one bus with the same id or an id equal to the controller's
  id. An `I2cDevice` id that clashes with another SoC device id is not
  refused by `soc_ir`; `pyqemu.construct.prepare`'s duplicate-id check
  refuses it (`DuplicateNameError`).
- S6 risk `qemu:U466`: the pinned DK2 DTB routes the I2C4 event through
  EXTI line 24 (and the error to SPI 96). EXTI is not modelled, so the
  event goes straight to GIC SPI 95; runtime GIC delivery is not
  exercised without a guest (`qemu:U407`), a Linux (S6) item.

**SoC Ethernet node** (`pyqemu/machines/stm32mp157.py`; D92
Q1/Q6/Q7/Q11, `qemu:U492`; the names below are proposed, awaiting user
approval):

- `eth_node(periph, gic, spis, *, mac=None, netdev=None,
  dma_view=None)` lowers the SVD MAC block `ETH_MAC_MMC` as the C
  `ETH_TYPE = 'stm32mp1-eth'` (U491), device id `ETH_ID = 'eth'`: one
  `ETH_MMIO_SIZE = 0x2000` mapping at `0x5800A000`, sysbus IRQ 0 `irq`
  on the GIC SPI of `ETH_IRQ = 'ETH1'` (61; `ETH1_WKUP` 62 and
  `ETH1_LPI` 142 unwired), `dma-memory` -> `ETH_DMA_VIEW =
  'nonsecure'`, `hclk` -> the fixed source `ETH_CLOCK = 'eth_hclk'` at
  `ETH_CLOCK_HZ = 266_500_000` (the DK2 AXI clock U-Boot printed in a
  full-chain boot log; that the ETHMAC/`stmmaceth` clock equals it is
  an inference (I), to verify in `qemu:U493`), the PHY at its default
  MDIO address 0. `soc_ir` replaces all three
  `ETH_SVD` blocks with it (`ETH_MTL`/`ETH_DMA` must lie inside the
  window, else `SchemaError`).
- `GATE_MEMBERS['eth'] == ('eth',)` (DECPROT 94); the ETH gate window
  is unchanged (`0x5800A000+0x2000`). `stm32mp15_etzpc.SVD_GROUP['ETH']`
  still lists the SVD blocks.
- `soc_ir(..., eth_mac=None, eth_netdev=None)`: `eth_mac` (unicast,
  not zero) is the NIC `mac` prop and BSEC OTP 57-58 (`mac_otp`,
  `ETH_MAC_OTP`: bytes 0-3 LE in word 57, 4-5 in word 58); `eth_netdev`
  (a `NetdevSpec`) becomes `MachineIR.netdevs` and the NIC `netdev`.
  With `strict_gates`, either on an SVD without `ETH_MAC_MMC` is
  `SchemaError`.
- DK2: `machine_ir(..., mac=ETH_MAC, eth=None)` with `ETH_MAC =
  '52:54:00:d2:00:01'`; `eth_netdev(value)` turns a `build`/`construct`
  `eth=` mapping (`add_netdev` kwargs with `kind`, optional `mac`,
  `slirp`) into `(NetdevSpec('eth0', ...), mac)`; `ETH_NETDEV = 'eth0'`.

## Pitfalls

- A lower-priority fallback overlay only sees holes the higher-priority
  region leaves; a QOM device that maps its whole peripheral and ignores
  a register internally never reaches `unimp` or an SVD fallback
  (`renode-model.md:254-257`; `docs/devel/memory.rst:200-219`). Use a
  generated table, leave holes, or override the implementation.
- `register_write_val` asserts `reg->data` (`hw/core/register.c:23-25`);
  do not build a `RegisterAccessInfo` block without allocated backing
  storage. A POR-only stateless fallback needs custom `MemoryRegionOps`.
- The QEMU Register API's unknown-register path warns with
  `LOG_GUEST_ERROR` and returns 0/ignores the write
  (`hw/core/register.c:194-198,223-227`); `unimp` uses `LOG_UNIMP`
  (`hw/misc/unimp.c:25,36`). Do not turn an uncovered register into a
  bus fault (D3).
- `create_unimplemented_device()`/`create_unimplemented_devices()` call
  `sysbus_realize_and_unref(..., &error_fatal)` (`include/hw/misc/unimp.h:70`;
  `hw/misc/unimp.c:112`). The pyqemu path must construct the
  `unimplemented-device` through the error-returning high-level wrapper
  and map it at priority `-1000`, or pre-validate; D11 forbids
  `error_fatal` reachable from Python (`.agents/decisions.md:80-89`).
- `clock_set_mul_div` applies the multiplier/divider to the **period**
  (`hw/core/clock.c:66-73`; `include/hw/core/clock.h:347-371`), not the
  frequency; STM32F405's `refclk` with `mul=8, div=1` runs at 168/8 =
  21 MHz (`hw/arm/stm32f405_soc.c:120-122`). A zero divider asserts
  (`hw/core/clock.c:144-146`); validate it in the schema.
- `ClockNode` is the qdev clock tree (`pyqemu/board.py:612-618`), not
  D5 emulated time/RTC (`pyqemu/board.py:72-80`) or the virtual-clock
  hook. Keep synchronization fields out of the machine IR (D5).
- Python peripheral callbacks must not call QEMU/wrappers; they are
  serialized by BQL+GIL, and no exception may cross C
  (`pyqemu/peripheral.py:23-56,83-113`). Their IRQ outputs are the
  class's `IRQ_OUTPUTS` (D44), declared in the IR as `irq_out`
  (`qemu:D45`). The shim's `reset(kind)` is required; `realize()` is
  rollback-safe; `unrealize()` runs once after a successful realize.
- Machine properties are limited to `WRITABLE_PROPS` (D27;
  `pyqemu/board.py:206-218`); firmware/file paths must not be passed
  through `MachineIR.props`. `qdev_realize`/`error_abort` paths are
  avoided by validation and the wrapper (`high-level-api.md:283-291`).
- An unrealized device left parented aborts at machine-ready; a realize
  failure is D26 (`high-level-api.md:451-478`). Validation before C
  avoids `qemu_init` `error_fatal` exits (R8,
  `pyqemu-adoption-plan.md:391`).
- Memory overlaps without an explicit priority are rejected by the
  high-level `MMIO.map` (`pyqemu/board.py:790-798`); equal-priority
  overlaps are a schema error, not a first-wins guess.
- Schema level: a `MemoryNode` carries `id`, `kind`, `base`, `size`,
  `priority`, `container`, `owner`, `read_only` and, for an alias,
  `alias_of`/`alias_offset`. `container` (U269) names a `container`
  node and makes `base` relative to it; `MMIOMapping.container` does
  the same for a device mapping. `owner` must be None in v0 (all
  helper regions are machine-owned; a device id is a `SchemaError`).
- High-level helper wiring (what a lowering would call): `Machine.add_ram`,
  `add_rom`, `add_alias` and `add_container` (U256, U269,
  `high-level-api.md` Memory) all take `priority=` and a `container=`
  `Region`, to which `MemoryNode.priority`/`container` map (a nonzero
  priority allows overlap). An
  alias target may be machine-owned, `m.ram` or a device's region
  (U268: the alias holds a reference on the device, and
  `Device.destroy()` of an aliased device is refused until
  `Region.remove()` removes the alias, U270). A `container=` must be
  machine-lifetime (the system memory, `m.ram` or a machine-owned
  region); a device region is refused (`ValueError`, C backstop). The
  generic C register-block construction helper is
  `Machine.add_register_block` (U257, section 7).
- No `derivedFrom` cycle is silently repaired (`NormalizeError`); a
  `dim` without an explicit `dimIncrement` is `NormalizeError`, while
  an overlapping `dim` stride is `RegisterConflictError`. Fixtures
  belong to U25 (R15) and are present (section 7).

## Findings and debts for the orchestrator

- **Generic SVD-backed register-block device**: delivered by `qemu:U257`
  as `pyqemu-regblock` (section 7, "U257 generic register block"); its
  rate-limited sink (OC2) by `qemu:U259` and its VMState table (OC7-A)
  by `qemu:U261` (both section 7); its per-register/field Python hooks
  (OC6-B) by `qemu:U266` (section 7); the migration of its hooks'
  declared state (`qemu:D41` C) by `qemu:U280` (section 7).
- **ROM/alias/container memory construction gap**: delivered by
  `qemu:U256` (`Machine.add_rom`/`add_alias`/`add_container`,
  `tests/pyqemu/test_memory.py`). An alias of a device MMIO region
  (`alias_of` naming an MMIO, allowed by section 2.2) is supported by
  `qemu:U268` at the `Machine.add_alias` level, with an owner reference
  and a `Device.destroy()` refusal; a device region as `container=` is
  refused. `qemu:U269` added `MemoryNode.container` (mapped to the
  helpers' `container=`) and `add_ram` `priority=`/`container=`, and
  fixed `MemoryNode.owner` to None in v0. `qemu:U24` implements the
  schema-side construction of an MMIO `alias_of` (a device's MMIO region
  0) and validates its window against the resolved region size. Open:
  device-owned memory regions (`owner` naming a device).
- **Per-register/field runtime Python hooks**: accepted by the user
  under OC6-B as an explicit D18 exception (store finding `qemu:U258`
  resolved); the C implementation and callback-cost measurement are
  delivered by `qemu:U266` (U23 delivered the Python model, U257 the
  attachment point), with the no-hook C fast path preserved (section 7,
  "U266 per-register/field hooks"). The U266 question whether a
  hooked block's hook state migrates was signed as `qemu:D41` option C
  and is delivered by `qemu:U280` (section 7, "U280 D41 C hook-state
  migration"): declared hook state migrates with the registers.
  Open from U280: whether a hook that keeps *undeclared* state should
  make the save fail instead of starting fresh on the destination
  (a strict mode; a user decision, not taken).
- **OC2 rate-limited warning sink** and **OC4 SVD/DTS resolve/hash/cache**
  (including the `cpp` + `dtc -@` pre-compile step with user flags):
  resolved in section 5 and tracked as store debt. The OC2 sink is
  delivered by `qemu:U259` and the SVD side of OC4 by U22; `qemu:U24`
  lands the construction lowering. The DTS preprocessing/DTB cache
  (`pyqemu/catalogue.py:compile_dtb`, U260) and the DTS importer
  (`pyqemu/dts.py`, U352; D63 Option A, D73) landed; the importer
  applies alias mappers (`mmio`/`irq`/`clocks`) to imported nodes.
  Remaining: `resolve_aliases` still emits `ALIAS-MAPPER-UNUSED` for a
  hand-written IR device whose mappers were not applied by an importer,
  and the imported IR stays partial (see section 7, U352 note).
- **Catalog hashes/licences and `U105` cross-check** remain U22 work
  (D22; D24 amendment `.agents/decisions.md:393-417`).
- **U23 deferred C path and signed choices**: the C `svd_stub`
  per-register/field hook path, its no-hook C fast path and the
  callback-cost measurement, deferred to store debt `qemu:U266` after
  `qemu:U257`, are delivered by U266; the U23 v0 scope and semantics
  questions were signed by the user on 2026-12-20 as `qemu:D38` option
  B (work order `qemu:U278`, implemented: section 7, "U278 D38 B
  implementation"), `qemu:D39` option A (no code change) and
  `qemu:D40` option B (work order `qemu:U279`, implemented: section 7,
  "U279 D40 B implementation"); U266 settles none of them.
- **Settled from U279 by `qemu:D42` (`qemu:U282`); implemented by
  `qemu:U24`/`qemu:U283`**: `REG-UNMODELLED` stays warning-only per D3;
  the construct layer surfaces `RegBlockDescriptor.diagnostics` in
  `ConstructionPlan.diagnostics`/`Construction.diagnostics` and warns
  without failing (`qemu:U283`; section 7, "U24/machine construction
  implementation"). Accepted layering: `Machine.add_register_block`
  itself still returns the device and does not attach the diagnostics
  (the C block still warns on access through the OC2 sink).
- **Settled from U278 by `qemu:D42` (`qemu:U284`); implemented by
  `qemu:U24`**: the error-class split stands (class follows what is
  wrong, not where it was caught: override target/op/allowlist and
  anonymous-link/empty-id mistakes are `OverrideError`; an override
  value that produces invalid machine IR is `SchemaError`, bad values
  of the OC8 keys stay `OverrideError` while those of the D38 targets
  are `SchemaError`); `DeviceNode.clock_out` values resolve at
  construction with `dev.clock_out(value)`; the normalized definition
  rejects an anonymous IRQ link (`SchemaError`, not override-addressable)
  while importers are to assign deterministic stable ids; `#` is
  rejected in every element id, including device, register and field
  ids; and the deferred alias rules (self-alias, `alias_of` cycles, an
  alias containing its own container) are validated before QEMU.
  `DeviceNode.bus_address` lowers through the `qemu:D43` bus-kind table
  (section 2.2), not a residual.
- **W5 STM32MP1 boot-chain S1-S3 landed** (`qemu:U460`
  `b15c2fb94f`, `qemu:U461` `e8f003189f`, `qemu:U463` `d03a9b6c91`,
  `qemu:U469` `0a9ec78be3`; section 7 "U460/U461/U469 ..."): generic
  `MaskRomTarget`/`MaskRomLoader`/`MaskRomHandoff` (`'mask-rom'`,
  DK2 `'rom'` target and `BOOT_CONTEXT`), stub build default, and the
  SoC `i2c` map (`I2cDevice`, `i2c_node`, DK2 `BOARD_I2C`). Open
  follow-ups: `qemu:U464` optional ECDSA signature verification,
  `qemu:U465` I2C4 ERR SPI 96 unwired, `qemu:U466` EXTI line 24 /
  runtime GIC delivery for I2C4 (S6 Linux risk), `qemu:U467` BL2
  `Rev.?`/BSEC OTP revision mismatch, `qemu:U470` OP-TEE S4 data abort
  at `0x33806ff0` (pc `0x3002440e`) and forced-reset loop; `qemu:U468`
  (BL2 DDR init panic) and `qemu:U469` are closed.

## References

- [`.agents/decisions.md`](../../decisions.md) — D3 (`.agents/decisions.md:27-40`),
  D1 (`:128-143`), D4 (`:144-157`), D5 (`:159-171`), D6 (`:173-199`),
  D8 (`:214-222`), D9 (`:224-236`), D11 (`:80-89`), D17 (`:300-316`),
  D18 (`:318-329`), D19 (`:331-340`), D20 (`:342-353`), D21 (`:355-363`),
  D22 (`:365-373`), D23 (`:375-391`), D24 (`:393-417`), D25 (`:419-430`),
  D26 (`:432-446`), D27 (`:448-461`)
- [`.agents/handover/E5.md`](../../handover/E5.md) — frozen E5 history and
  the open fallback/questions left to U21/U22
- [`pyqemu-adoption-plan.md`](pyqemu-adoption-plan.md) — U5 layering
  (`:208-263`), precedence (`:225-240`), 1P track (`:350-365`), risk
  register R1/R3/R15/R19 (`:377-402`)
- [`renode-model.md`](renode-model.md) — SVD and user intent
  (`:116-142,244-261`), hooks/precedence (`:144-163,230-242`),
  machine components (`:297-440`)
- [`high-level-api.md`](high-level-api.md) — `Machine`/`CPU`/`Memory`/
  `Bus`/`Device`/`Clock` (`:45-206`), ownership/errors (`:208-291`),
  M1 hook phases (`:293-373`), D26/D27 (`:451-497`)
- [`python-peripheral-api.md`](python-peripheral-api.md) — Python
  peripheral lifecycle/API (`:385-526,734-812`), D4 threading/GIL and
  error boundary (`:528-732`), U230 option B (`:10-12,448-456`)
- [`binding-boundary.md`](binding-boundary.md) — module boundary and
  process model (`:121-153`), ownership/error rules (`:218-230`)
- [`interconnect-protocol.md`](interconnect-protocol.md) — D6 typed
  ports and wire protocol (interface point only)
- [`virtual-clock-hook.md`](virtual-clock-hook.md) — D5 virtual clock
  hook (interface point only)
- `include/hw/core/register.h`, `hw/core/register.c`,
  `include/hw/misc/unimp.h`, `hw/misc/unimp.c`,
  `include/hw/arm/stm32f405_soc.h`, `hw/arm/stm32f405_soc.c`,
  `hw/arm/netduinoplus2.c`, `include/hw/core/boards.h`,
  `hw/core/machine.c`, `include/hw/core/clock.h`, `hw/core/clock.c`,
  `include/hw/core/sysbus.h`, `include/hw/core/qdev-clock.h`
- `docs/devel/qom.rst`, `docs/devel/memory.rst`, `docs/devel/reset.rst`
  ([`../../../docs/devel/qom.rst`](../../../docs/devel/qom.rst),
  [`../../../docs/devel/memory.rst`](../../../docs/devel/memory.rst),
  [`../../../docs/devel/reset.rst`](../../../docs/devel/reset.rst))
- `pyqemu/board.py`, `pyqemu/peripheral.py`,
  `pyqemu/qemu/pyqemu-board.c`
- W5 boot-chain S1-S3: `pyqemu/firmware.py`, `pyqemu/machines/stm32mp157.py`,
  `pyqemu/machines/stm32mp157c_dk2.py`,
  `pyqemu/machines/stm32mp1_boot.py`, `pyqemu/machines/meson.build`,
  `tests/pyqemu/test_board_firmware.py`,
  `tests/pyqemu/test_stm32mp1_boot.py`,
  `tests/pyqemu/test_stm32mp1_ostl_boot.py`
- [`.agents/knowledge/INDEX.md`](../INDEX.md) — local documentation index
