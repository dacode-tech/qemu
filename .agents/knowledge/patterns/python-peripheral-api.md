# Python peripheral API and execution model

Store: `qemu:U26` · Epic: E6 · Wave W14 · Decisions: D4 (signed
2026-12-07), D11, D1, D9, D17, D21, D18/D20/D23/D26 · Status: design
note for user review; no implementation until reviewed. Downstream:
`qemu:U27` (MemoryRegion bridge), `U28` (realize/reset/unrealize),
`U29` (error and GIL boundary), `U30` (example and test).

Fork path note: this tree keeps `MemoryRegion` in
`include/system/memory.h` (`docs/devel/memory.rst:366`) and the device
API in `include/hw/core/qdev.h`; the pre-reorganisation names
`include/exec/memory.h` and `include/hw/qdev-core.h` do not exist here.
Every citation below uses the paths present in this worktree.

## When to Use

Before `qemu:U27`-`U30` write the Python peripheral shim, its
MemoryRegion bridge, lifecycle hooks, error/GIL boundary or example.
It fixes the API and lifecycle contract those units share. It does not
re-open a signed decision; section 9 lists the choices D4/D11 leave to
user review.

## Status convention

**Validated** bullets cite a source line or a signed decision in
`.agents/decisions.md`. **Proposed** bullets are the design this note
asks the user to review; they are not implemented or measured yet.
Nothing in this note was compiled or run.

## 1. Decision baseline and relation to the high-level API

**Validated:**

- D4: start with main-loop-only Python callbacks; measure before an
  iothread; free-threaded CPython and Cython `nogil` are an orthogonal
  later evaluation (`qemu:U76`), not a dependency; the wrapper layer
  owns lifetime and error conversion and no Python exception crosses a
  C callback (`.agents/decisions.md:144-154`). User direction confirmed
  2026-12-17: start with the recommended model and only add an iothread
  if measurement shows benefit.
- D11: generated `.pxd` stays raw; lifetime, `Error **` conversion, GIL
  and the no-`error_fatal`/`error_abort` rule live in the hand-written
  wrapper (`.agents/decisions.md:80-89`; `binding-boundary.md:218-230`).
- D21: in-process Python peripherals (G3) provide the first external
  ports; U26/U27 implement the API and MemoryRegion bridge
  (`.agents/decisions.md:349-357`). The D6 link's typed ports include
  `mmio`, `mem`, `gpio` and `irq`
  (`interconnect-protocol.md:128-135,232-238`); its QEMU endpoint is a
  Python peripheral (`interconnect-protocol.md:300-323`).
- D18: IR/DTS/SVD are construction-time only; the only Python on the
  runtime path is a Python peripheral (E6) and connector/medium
  communication (E8) (`.agents/decisions.md:312-323`;
  `pyqemu-adoption-plan.md:214-224`).
- D9: Renode is a behavioural reference only; no code is copied
  (`.agents/decisions.md:218-230`; `renode-model.md:235-241`).
- D1/D17/D23: one machine per process; per-target extension over a
  shared target-independent core; QOM's type table is process-global
  (`.agents/decisions.md:128-142,294-310,369-385`;
  `multi-instance-isolation.md:13-17`; `binding-boundary.md:48-101,121-153`).
- The high-level API already owns `Machine`, `Device`, `Bus`, `Clock`,
  `Memory`/`Region`, the M1 construction hook and the error classes;
  Python peripherals are an explicit non-goal of that note
  (`high-level-api.md:24-43`). A peripheral composes those wrappers and
  adds no second ownership scheme (`high-level-api.md:199-230`).

**Proposed design:**

- The Python peripheral layer sits above the high-level API in
  `pyqemu.board` (or a sibling module it re-exports). It is usable in an
  L3 override / L4 part (`pyqemu-adoption-plan.md:266-276`) and in
  `build(m)` inside the M1 hook (`high-level-api.md:284-364`).
- Construction happens only inside the hook, with the BQL and GIL held,
  as every existing `Device` construction does (`high-level-api.md:325-345`).

## 2. How a Python class becomes a qdev Device

### Validated: QOM and qdev facts

- A QOM type is registered once (`TypeInfo`, `type_register_static`),
  has one class object, and instances are made with `qdev_new()` /
  `object_new()`; `qdev_new()` returns a reference count of 1
  (`docs/devel/qom.rst:65-103`; `include/qom/object.h:633-643,984-999`;
  `include/hw/core/qdev.h:409-419`).
- Device construction order is `instance_init` (may not fail, no side
  effects outside the instance, adds instance properties), pre-realize
  property setting, then `realize` (may fail, must be re-entrant).
  Static properties cannot be set after successful realization
  (`include/hw/core/qdev.h:15-55`).
- `qdev_realize()` plugs the device into a bus and realizes it, taking
  references, and auto-parents under `/machine/unattached` only when the
  device has no parent; on failure it unparents only that automatic
  parent (`hw/core/qdev.c:265-304`). `qdev_unrealize()` sets the
  `realized` property false (`hw/core/qdev.c:315-318`), which runs child
  bus unrealize, vmstate unregister and `DeviceClass.unrealize`
  (`hw/core/qdev.c:594-621`). A failure after `DeviceClass.realize`
  returned success calls `DeviceClass.unrealize` on the unwind path
  (`hw/core/qdev.c:627-641`); a failure inside `DeviceClass.realize`
  does not (`hw/core/qdev.c:528-533,643-644`).
- `qdev_unrealize()` itself passes `&error_abort`
  (`hw/core/qdev.c:315-318`); the wrapper notes it is the one C callee
  that does (`pyqemu/qemu/_qemu.pyx:54-60`).
- `TYPE_DEVICE` provides the `realized`, `hotpluggable`, `hotplugged`
  and `parent_bus` class properties (`hw/core/qdev.c:789-796`).
  `Device.props` in the high-level API reads any property but writes
  only before realize, with Python-side name/type checks
  (`pyqemu/board.py:817-825`; `high-level-api.md:158-160`).
- The high-level `Device(type, **props)` calls `qdev_new`, sets props,
  and `Machine.attach()` parents and realizes it; a realize failure is
  D26: poison the construction, unparent, raise `RealizeError`
  (`pyqemu/board.py:749-769,1235-1300`; `high-level-api.md:144-183,451-468`).

### Proposed: one generic shim type, per-instance binding

- Register **one** fork-only QOM type, `pyqemu-peripheral`, parented to
  `TYPE_SYS_BUS_DEVICE`, once when the extension loads. It is not
  registered per Python class: per-class QOM types would be
  process-global, one-time registration (the reason M2 was not taken,
  `pyqemu-adoption-plan.md:306-309`, `multi-instance-isolation.md:13-17`).
  Python class identity lives in the bound per-instance Python object.
- `TYPE_SYS_BUS_DEVICE` is the base because it gives `sysbus_init_mmio`
  (`include/hw/core/sysbus.h:71-86`), the existing U18
  `Device.mmio[n].map()`/`irq_out`/`gpio_in` wiring
  (`pyqemu/board.py:617-871`), and reset traversal: the machine
  registers the default sysbus as resettable
  (`hw/core/machine.c:1755-1766`), so devices on the sysbus tree are
  reset with the machine.
- Binding is per instance. `Machine.add_peripheral(obj, ...)` in
  `pyqemu.board`, inside `build(m)` only:
  1. Validate in Python before C: `obj` is a `Peripheral` instance;
     region specs are valid (non-empty names, `size > 0` and
     non-wrapping, `impl.unaligned` only with `valid.unaligned` because
     `memory_region_init_io` asserts that at `system/memory.c:1517`,
     callback overrides present); name and map range are checked like
     `add_ram`/`MMIO.map` (`pyqemu/board.py:440-465,642-682,1196-1215`).
  2. Create the shim with the existing `qdev_new("pyqemu-peripheral")`
     path (`Device` owns the creation ref).
  3. Bind the Python instance and its callback vtable to the C shim
     before realize. The shim stores only C pointers, region specs and
     an opaque callback handle; the Python object holds the model state.
  4. `Machine.attach()` parents and realizes it. The shim's
     `DeviceClass.realize` initializes its `MemoryRegion`s, registers
     them with `sysbus_init_mmio`, then calls Python `realize()`. A
     Python failure on this path is a D26 component realize failure
     (`RealizeError` at the call, construction poisoned, device
     unparented; `high-level-api.md:451-468`).
  5. Map regions after successful realize: `base=`/`map=` options use
     the existing `Device.mmio[n].map(addr, priority)` (system memory,
     U18) or the U27 container mapping below. Mapping into system
     memory uses `sysbus_mmio_map`/`_overlap`
     (`hw/core/sysbus.c:121-190`).
- `add_peripheral()` returns the existing `Device` wrapper (with a
  `.peripheral` view of the Python instance) so `.handle`, `.path`,
  `.props`, `.mmio`, `.irq_out`, `.gpio_in`, `.clock_in`, `.clock_out`,
  `.reset` and `.destroy` keep their U18 semantics and lifetime
  (`high-level-api.md:144-183`). `PyPeripheral(MyClass)` is the binding
  descriptor the future IR/L3 override uses
  (`pyqemu-adoption-plan.md:272`); `add_peripheral` is its in-hook
  implementation.

### Properties

- **Validated:** qdev property callbacks can be added in `instance_init`
  (must be side-effect-free) or in `realize` (then not introspectable
  before realization) (`include/hw/core/qdev.h:32-40`). Dynamic property
  addition has `object_property_try_add()` and `object_property_add()`;
  the latter is deprecated and hard-codes `error_abort`
  (`include/qom/object.h:1178-1230`), which D11 forbids reachable from
  Python.
- **Proposed v0:** Python configuration is passed to the Python
  constructor / `PyPeripheral` options, not injected as QOM properties.
  `dev.props` exposes only the standard `TYPE_DEVICE`/sysbus properties.
  Adding Python-backed QOM properties is open question Q4: if needed,
  prefer read-only properties added in `realize` with
  `object_property_try_add()` and a guarded getter trampoline; writable
  properties need a per-property safety proof like D27
  (`.agents/decisions.md:442-455`). Per-class QOM types with
  `device_class_set_props` (`include/hw/core/qdev.h:913-946`) are not
  proposed for v0.

### Python object lifetime vs QOM refcount

- **Validated:** QOM owns the C object; `object_ref`/`object_unref`
  control lifetime and `object_unparent` removes it from the tree
  (`include/qom/object.h:1138-1154,1408`). A wrapper holds one
  `ObjectHandle` = one QOM reference; borrowed pointers never outlive
  their owner (`high-level-api.md:199-218`; `high-level-api.md:33-37`).
  A `MemoryRegion` is owned by its owner object and takes a reference
  on that owner while in use (`docs/devel/memory.rst:138-197`;
  `include/system/memory.h:1060-1086`; `system/memory.c:1721-1743`).
- **Proposed ownership chain:**
  - Python model state is a plain Python instance. It holds no QOM
    handle or C pointer; the high-level wrapper (or the returned
    `Device`) holds the `ObjectHandle`.
  - The C shim holds one strong `PyObject *` reference (INCREF) to the
    Python instance/binding while bound, so a mapped region that keeps
    the device owner alive (`system/memory.c:1721-1743`) also keeps the
    Python state alive during a guest access.
  - The reference is released exactly once, in the shim's `unrealize`
    after the Python `unrealize` callback returns; if the device is
    never realized (or realize fails before the callback succeeds), it
    is released in `instance_finalize` instead. A `released` flag makes
    this idempotent.
  - The device's `MemoryRegion`s are initialized with
    `memory_region_init_io(mr, OBJECT(dev), ops, opaque, name, size)`
    (`include/system/memory.h:1090-1109`; `system/memory.c:1513-1520`),
    so the device is their owner and QOM child parent
    (`system/memory.c:1234-1243`). The Python side never holds a raw
    `MemoryRegion *`.
  - A device that is mapped keeps its owner alive, so dropping the
    Python wrapper alone is a leak, not a use-after-free
    (`high-level-api.md:172-178`). Teardown is explicit (section 4).
  - No mutable module-global or class-level state holds per-device
    data; QOM type registration is one-time and immutable. This is
    what lets two peripheral instances coexist and lets a second
    instance work after a construction-time destroy.

## 3. MemoryRegion declaration and ownership

### Proposed: region specification

A Python peripheral declares zero or more MMIO regions as immutable
descriptors, either at class level or passed to `PyPeripheral`:

```python
@dataclass(frozen=True)
class AccessSize:
    min: int = 1
    max: int = 8
    unaligned: bool = False

class Endian(Enum):
    NATIVE = 0       # DEVICE_NATIVE_ENDIAN
    BIG = 1          # DEVICE_BIG_ENDIAN
    LITTLE = 2       # DEVICE_LITTLE_ENDIAN

@dataclass(frozen=True)
class MMIORegion:
    name: str
    size: int
    endian: Endian = Endian.NATIVE
    valid: AccessSize = AccessSize()
    impl: AccessSize = AccessSize()
    container: Optional[Region] = None   # None = system memory
    priority: int = 0                    # used with overlap
    accepts: Optional[Callable[[int, int, bool, Attrs], bool]] = None
```

**Validated constraints the shim must honour:**

- `MemoryRegionOps` has `read`/`write` and `read_with_attrs`/
  `write_with_attrs`; the attrs variants exist for devices that depend
  on transaction attributes or must return an error (`MemTxResult`)
  (`docs/devel/memory.rst:336-344`;
  `include/system/memory.h:292-352`).
- `valid.min/max_access_size` and `valid.unaligned` are guest-visible
  constraints; outside them QEMU reports a machine-check/decode error.
  `impl.min/max_access_size` and `impl.unaligned` are implementation
  constraints: the core splits/rounds accesses to the implemented sizes
  (`docs/devel/memory.rst:346-361`; `include/system/memory.h:317-351`).
  `valid.max_access_size == 0` means "all valid"; otherwise size bounds
  are enforced in `memory_region_access_valid()` and the dispatch
  returns `MEMTX_DECODE_ERROR` on rejection
  (`system/memory.c:1343-1383,1408-1430,1458-1502`). Defaults in
  `access_with_adjusted_size` are min 1, max 4 when the `impl` fields
  are zero (`system/memory.c:539-544`).
- Endianness is the `MemoryRegionOps.endianness` field
  (`include/system/memory.h:30-35,316`); the core converts between
  guest access endianness and the region's endianness before/after the
  callback (`system/memory.c:361-375,562-571,1428,1476`).
- `valid.accepts` is an optional callback that rejects a transaction
  (`include/system/memory.h:328-335`; `system/memory.c:1349-1356`).
- Mapping: `memory_region_add_subregion()` / `_overlap()` add a region
  to a container at an offset; `_overlap()` takes a signed priority
  where highest wins, and `memory_region_del_subregion()` removes it
  (`include/system/memory.h:2084-2141`; `docs/devel/memory.rst:200-257`;
  `system/memory.c:2532-2569`). An `AddressSpace` is a root (or
  intermediate) container; a region becomes guest-visible by being in
  that container's graph (`docs/devel/memory.rst:19-24,259-282`).
  `sysbus_mmio_map[_overlap]` is the system-memory special case
  (`hw/core/sysbus.c:121-168`).

**Proposed bridge (U27):**

- The shim installs **only** `read_with_attrs` / `write_with_attrs` in
  each region's `MemoryRegionOps`, so every Python callback receives
  `MemTxAttrs` and can return `MemTxResult`; it leaves `read`/`write`
  NULL. The memory core selects the attrs path when the plain pointer is
  NULL (`system/memory.c:1393-1404,1488-1500`).
- The Python-facing `read`/`write` methods may return an integer/None
  as the success case and signal a bus error by raising a typed
  `PeripheralAccessError` carrying a `MemTxResult` (section 6). An
  optional `accepts` is installed as the `MemoryRegionOps.valid.accepts`
  trampoline with the same GIL/error barrier; returning false maps to
  the core's decode-error path.
- Each region owns a `MemoryRegionOps` copy and a per-region opaque
  context in the device allocation because endianness, `valid`, `impl`
  and the callback table differ per region; `memory_region_init_io`
  stores the pointer for the region's lifetime
  (`system/memory.c:1504-1520`), so the ops must outlive the
  `MemoryRegion`.
- Defaults recommended for review: `valid = AccessSize(1, 8, False)`
  and `impl = AccessSize(1, 8, False)`. A model that handles only
  1/2/4-byte registers sets `valid.max=4` or `impl.max=4`; the core
  will split accesses accordingly (`docs/devel/memory.rst:355-361`).
  `impl.max=0` is not used as a default because QEMU then assumes a
  4-byte maximum (`system/memory.c:542-544`).
- Mapping follows the existing wrapper rule: without an explicit
  priority, Python pre-checks overlap and raises `ValueError`; with a
  priority the region is added with
  `memory_region_add_subregion_overlap()`
  (`pyqemu/board.py:642-682,672-681`;
  `system/memory.c:2540-2547`). `container=None` uses the system
  memory/sysbus path; a non-`None` `Region` container uses
  `memory_region_add_subregion()`/`_overlap()` and
  `memory_region_del_subregion()` directly. The wrapper records each
  mapping it made so `Device.destroy()` can unmap it
  (`pyqemu/board.py:786-787,940-943`).
- Ownership: guest-accessible backing storage is Python-owned (the
  model's fields/bytearray); the shim does not create a RAM region or a
  C buffer in v0. A `memory_region_init_io()` region has no host RAM
  backing; every access goes through the callbacks
  (`docs/devel/memory.rst:39-42`). RAM/ROM backing for a Python
  peripheral would need a separate ownership rule and is out of v0.
- Bounds: the memory core decodes addresses and splits at flatview
  boundaries, but the shim also checks `offset <= size` and
  `access_size <= size - offset` with no overflow before calling
  Python; a violation returns `MEMTX_DECODE_ERROR`. QEMU's re-entrancy
  guard returns `MEMTX_ACCESS_ERROR` on re-entrant IO to the same
  device unless disabled (`system/memory.c:546-557`;
  `include/hw/core/qdev.h:291-295`); the Python shim must not set
  `disable_reentrancy_guard`.

## 4. Lifecycle

### Proposed phase contract

| Phase | Trigger | BQL / GIL | Python callback / rule |
|---|---|---|---|
| bind | `add_peripheral` before `qdev_realize` | held / held | no Python call in `instance_init`; Cython INCREFs the instance and stores the callback table |
| realize | shim `DeviceClass.realize` | held / held | initialize region MRs, `sysbus_init_mmio`, then `Peripheral.realize()`; a raise sets `Error **`, returns false, and does **not** get a QEMU `unrealize` call (`hw/core/qdev.c:528-533,643-644`) |
| map | after realize, in `add_peripheral` or `Device.mmio[n].map` | held / held | not mapped before realization; overlap validated first |
| MMIO | memory core dispatch | BQL held by core; GIL taken at boundary | `read`/`write`/`accepts` |
| reset | resettable `phases.hold` | held / held | `reset(kind)` restores model reset state |
| unrealize | shim `DeviceClass.unrealize` or `device_unparent` | held / held | unmap/disable regions, `Peripheral.unrealize()`, release the Python ref exactly once |
| finalize | QOM finalization | held / held | free shim arrays/regions; release the Python ref if never realized |

### Realize and partial-realize failure

- `DeviceClass.realize` may fail and must be re-entrant
  (`include/hw/core/qdev.h:32-33`). The shim's own state changes
  (region allocation and `sysbus_init_mmio`) are owned by the device and
  freed at finalize if realize fails; no region is mapped before
  realize, so a failure has no guest-visible mapping to undo.
- Python `realize()` must be atomic: because QEMU does not call
  `unrealize` after a failed `DeviceClass.realize`, the Python method
  itself must leave instance state rolled back (or unusable) on an
  exception. The shim records `realize_ok = False`; `unrealize` only
  calls Python if `realize_ok` is true.
- If a step after `DeviceClass.realize` succeeds fails, QEMU calls
  `DeviceClass.unrealize` (`hw/core/qdev.c:627-641`); the shim calls
  Python `unrealize()` and clears its realization state.
- Inside the M1 construction hook, a Python peripheral realize failure
  is D26: `RealizeError` at the call, construction poisoned, device
  unparented, `Machine.local` raises `ConstructionError`, machine never
  runs (`.agents/decisions.md:426-440`; `high-level-api.md:451-468`;
  `pyqemu/board.py:1286-1297`). A mapping/overlap validation error
  should be raised before realize where possible to stay recoverable.

### Reset

- **Validated:** reset uses the Resettable interface; phases are
  `enter` (local state, no effects on other objects), `hold` (effects
  on other objects allowed), `exit` (leaving reset)
  (`include/hw/core/resettable.h:46-90`; `docs/devel/reset.rst:118-150,163-240`).
  All reset control requires the BQL (`docs/devel/reset.rst:20-22`;
  `include/hw/core/resettable.h:50`). Reset types are
  `RESET_TYPE_COLD`, `SNAPSHOT_LOAD`, `WAKEUP` and the two S390 types;
  unknown types must be treated as cold (`docs/devel/reset.rst:30-69`;
  `include/hw/core/resettable.h:37-43`). A device on the sysbus tree is
  reset when the machine resets because the default sysbus is
  registered resettable (`hw/core/machine.c:1755-1766`); direct reset
  uses `device_cold_reset()` (`pyqemu/board.py:872-875`;
  `include/hw/core/qdev.h:872-879`).
- **Proposed:** the shim installs a **`phases.hold`** callback through
  `resettable_class_set_parent_phases()` (saving and chaining the
  parent phases; `include/hw/core/resettable.h:225-236`;
  `docs/devel/reset.rst:219-228`) and does not use the deprecated
  `DeviceClass.legacy_reset` (`include/hw/core/qdev.h:973-985`). One
  Python `reset(kind)` callback is called in hold, where it may both
  restore local state and drive outputs/IRQ reset levels. `ResetType` is
  mapped to a Python enum (`COLD`, `SNAPSHOT_LOAD`, `WAKEUP`,
  `S390_CPU_INITIAL`, `S390_CPU_NORMAL`); an unknown value maps to
  `COLD`. Reset never frees the Python object, regions or handles
  (`high-level-api.md:228`). `reset` is a required override on a
  `Peripheral` subclass (`add_peripheral` rejects a class that does not
  override it); it resets the model's Python-provided state to the
  values the model documents as power-on/reset values. A reset
  exception has no `Error **` channel: log it, clear it, and continue
  (section 6).

### Read/write

- A guest access enters the shim's `read_with_attrs`/`write_with_attrs`
  with a region-relative offset and size already validated by the core
  (`system/memory.c:1408-1430,1458-1502`). The shim checks bounds and
  realized state, then calls Python with `(region_index, offset, size,
  attrs)`; a read returns an integer masked to `size` bytes, a write
  receives an integer masked to `size` bytes. No exception leaves the
  shim; errors become `MemTxResult` bits (`include/exec/memattrs.h:82-91`).

### Unrealize, destroy, close, second instance

- **Validated teardown order:** unmap -> unrealize -> unparent -> unref
  (`high-level-api.md:213-218`); the U18 wrapper checks everything
  before changing anything and runs `_sysbus_mmio_unmap`,
  `qdev_unrealize`, `object_unparent`, then releases its handle
  (`pyqemu/board.py:877-949`). `Device.destroy()` is hook-only before
  machine-ready in v0; hot-unplug is not implemented
  (`high-level-api.md:168-178,591-598`). `Machine.close()` releases
  wrappers newest first and calls `qemu_cleanup()` once; the process
  cannot host another machine (`pyqemu/board.py:1383-1417`;
  `high-level-api.md:69-74`). After cleanup, the post-cleanup guard
  rejects every QOM/BQL call (`pyqemu/qemu/_qemu.pyx:413-444,541-551`;
  `high-level-api.md:541-551`).
- **Proposed:** shim `unrealize` first removes/disables its regions from
  guest visibility (the wrapper already unmaps; the shim is defensive
  and idempotent), sets `realize_ok = False`, calls Python `unrealize()`
  (exceptions logged, not returned), then releases the Python reference.
  All later MMIO entries return `MEMTX_DECODE_ERROR` without touching
  Python. If the device was never realized, finalize performs the
  release. `Device.destroy()` before machine-ready then allows a second
  Python peripheral instance in the same machine: state is per-instance,
  the QOM type is registered once and not mutated, and no module-global
  singleton is used.
- A second **machine** still requires a second process (D1, D23;
  `.agents/decisions.md:128-142`; `binding-boundary.md:121-142`); the
  extension's single-shot guards remain. In-process single-machine is
  the test path; `Machine.spawn` is the multi-machine path
  (`high-level-api.md:347-356`).

## 5. Threading and GIL

### Validated: where QEMU invokes callbacks

- QEMU runs QOM, qdev and the memory API with the BQL; the wrapper never
  takes the BQL itself (`pyqemu/qemu/_qemu.pyx:77-120,462-475`;
  `high-level-api.md:219-227`). Reset control requires the BQL
  (`docs/devel/reset.rst:20-22`).
- MMIO dispatch is synchronous: the flatview read/write path calls
  `prepare_mmio_access()`, which takes the BQL if it is not already
  held and the region is not `lockless_io`, then calls
  `memory_region_dispatch_read()`/`_write()` and releases the BQL if it
  took it (`system/physmem.c:3242-3255,3293-3319,3389-3414`). The docs
  state that IO memory is protected by the BQL, and a region that does
  not use the BQL does its own locking
  (`docs/devel/multi-thread-tcg.rst:225-236`). Thus an MMIO callback
  runs on the thread that performed the access — which may be a vCPU
  thread or the main-loop thread — with the BQL held.
- `Machine.run()` releases the GIL around `qemu_main_loop()` so threads
  holding the BQL can take the GIL; the lock order is BQL then GIL
  (`pyqemu/qemu/_qemu.pyx:1468-1492`; `high-level-api.md:225-227`).
  The `pyqemu-board` construction hook already uses
  `noexcept with gil` and catches `BaseException`
  (`pyqemu/qemu/_qemu.pyx:1692-1701,2002-2036`; `high-level-api.md:339-345`).
- An `IOThread` is a separate event loop with an `AioContext`; code in
  an iothread does not hold the BQL, and legacy main-loop APIs cannot be
  used there (`docs/devel/multiple-iothreads.rst:14-42,54-75,91-110`).
  `memory_region_enable_lockless_io()` exists for regions that provide
  their own locking (`include/system/memory.h:2031-2039`).

### Proposed: v0 execution model under D4

- No Python callback thread and no `IOThread` in v0. The Python
  peripheral relies on QEMU's BQL-serialized execution: **every callback
  entry asserts the BQL is held and acquires the GIL for the duration of
  the Python call**, then releases the GIL before returning to QEMU.
  This covers realize/unrealize/reset (lifecycle thread holding the BQL)
  and read/write/accepts (accessing thread holding the BQL).
- This is the recommended reading of D4's "main-loop-only": callbacks
  run inline in QEMU's main-loop/BQL serialized world, with no iothread
  and no BQL-free region. Literal thread affinity (only the thread that
  runs `qemu_main_loop`) is **open question Q1**: `system/physmem.c`
  invokes MMIO callbacks on the accessing vCPU thread under the BQL, so
  a literal rule requires marshalling those accesses to the main loop
  (bottom half/eventfd plus a vCPU wait and BQL handoff) — a new design
  with latency and deadlock tradeoffs that must be measured before
  adoption. `interconnect-protocol.md:321-323` already notes that a
  relayed MMIO read from a Python peripheral blocks the vCPU for one
  round trip and that G3 I/O integration with the main loop is decided
  in E6/U37.
- Because the BQL is held across every callback, Python callbacks for
  all peripherals are mutually serialized and serialized against
  reset/unrealize in v0; the shim must not enable `lockless_io`
  (`include/system/memory.h:2031-2039`). If callbacks are entered from
  a thread where QEMU does not hold the BQL, the shim refuses: log/return
  `MEMTX_ACCESS_ERROR` (or set an `Error **` for realize) and do not call
  Python.
- GIL mechanics: use `PyGILState_Ensure`/`PyGILState_Release` in C, or
  Cython `cdef ... noexcept with gil` trampolines (paired release on
  every path; `pyqemu/qemu/_qemu.pyx:1692-1701`). Acquisition is
  re-entrant when QEMU calls back on a thread already holding the GIL
  (for example `m.memory.read` during construction/tests, or the
  construction hook). Never take the BQL while holding the GIL in a
  callback path; the order is always BQL then GIL
  (`high-level-api.md:225-227`). Do not release the GIL around QEMU
  calls from inside a callback; there are no QEMU calls allowed inside a
  callback (below).

### The exception barrier

- Every C-to-Python entry catches `BaseException` and returns a C value:
  `Error **`/bool for realize, `MemTxResult` for read/write/accepts, and
  void (log and clear) for reset/unrealize (D11;
  `.agents/decisions.md:80-89`; `binding-boundary.md:218-230`;
  `.agents/pitfalls.md:62-66`). This avoids Renode's partial conversion
  that rethrows most exceptions into the bus access
  (`renode-model.md:195-198,237`).
- Clear the Python error state on every caught path and preserve a
  message for logging/`Error **`; never call `error_fatal`,
  `error_abort`, `abort()` or `exit()` from a Python error path
  (`binding-boundary.md:223-227`; `qemu-global-state.md:471-475`).

### Callback re-entry rules

- Inside `realize`, `reset`, `read`, `write`, `accepts` and `unrealize`,
  Python may touch only the peripheral's own instance state and pure
  Python helpers. It must not:
  - call QEMU/QOM/memory APIs, or the high-level `Machine`, `Device`,
    `Memory`, `Region`, `Clock` or `Bus` wrappers;
  - create, realize, unmap, destroy or reset any device or region;
  - block on I/O, locks, threads, `time.sleep` or wait for the main loop;
    or call another QEMU entry point.
- The wrapper enforces this with a thread-local / binding-level
  `in_callback` flag (a high-level call from inside a callback raises
  `RuntimeError` before touching C). QEMU's own device re-entrancy guard
  independently rejects re-entrant IO on the same region with
  `MEMTX_ACCESS_ERROR` (`system/memory.c:546-557`).
- Callbacks are short: they hold the BQL and the GIL, so a long callback
  stalls vCPUs and the main loop and blocks other Python callbacks. A
  peripheral that needs a long computation, blocking I/O or another
  thread must move it out of the callback model; deferring to an
  iothread is a later measured change.

### Moving to an iothread later

- D4 requires measurement before any iothread. If measurement in U30
  shows callback cost matters, the later step needs:
  1. an `IOThread`/`AioContext` to own Python callback execution, with
     the memory core dispatching requests to it (notifier/BH) or the
     region marked lockless with its own locking
     (`docs/devel/multiple-iothreads.rst:54-75,91-110`;
     `include/system/memory.h:2031-2039`);
  2. a decision on the lock: an iothread does not hold the BQL
     (`docs/devel/multiple-iothreads.rst:73-75`), so either the Python
     callback becomes BQL-free and thread-safe (no QOM/memory API, no
     BQL-protected model state) or it re-takes the BQL, losing the
     reason for the iothread;
  3. a latency/deadlock design for synchronous MMIO from vCPU threads
     (a vCPU cannot simply hold the BQL and wait on the iothread);
  4. a GIL analysis: one CPython interpreter still has one GIL, so an
     iothread does not make Python callbacks parallel unless the
     free-threaded/nogil evaluation (`qemu:U76`, D4) is also taken.
- The Python class API and error conversion can stay unchanged; only
  the dispatch/ownership layer should differ.

## 6. Error model

**Validated:**

- `MemTxResult` is a bitwise-OR of `MEMTX_ERROR`, `MEMTX_DECODE_ERROR`
  and `MEMTX_ACCESS_ERROR`; `MEMTX_OK` is zero, and results of split
  accesses are OR-ed (`include/exec/memattrs.h:82-91`).
- The high-level Python classes map QEMU `Error **` to `QEMUError` and
  subclasses (`UnknownPropertyError`, `RealizeError`,
  `MemoryAccessError`, `ConstructionError`) and reject bad arguments
  before C (`pyqemu/qemu/_qemu.pyx:340-410`;
  `high-level-api.md:231-283`). `MemoryAccessError` is for Python-issued
  memory transactions; callback-side errors are distinct below.
- D11 forbids `error_fatal`/`error_abort` reachable from Python
  (`.agents/decisions.md:80-89`; `binding-boundary.md:223-227`).

**Proposed mapping:**

| Direction | Conversion |
|---|---|
| Python config -> QEMU | `ValueError`/`TypeError`/`KeyError` before C (bad region name/size/alignment/overlap, bad callback, bad property); never reach a C assert such as `memory_region_init_io`'s `impl.unaligned` check (`system/memory.c:1517`) |
| QEMU `Error **` -> Python | existing `QEMUError`/`RealizeError` conversion; a shim realize failure becomes `RealizeError`, then D26 `ConstructionError` if inside the hook (`high-level-api.md:231-253,451-468`) |
| Python `realize` raise -> QEMU | catch `BaseException`, turn it into a non-variadic error message on `Error **` (the `pyqemu_board_error` pattern, `pyqemu/qemu/_qemu.pyx:399-410`), return false; no exception crosses C |
| Python `read`/`write`/`accepts` -> QEMU | catch `PeripheralAccessError` subclasses and return their `MemTxResult` bits; any other `BaseException` returns `MEMTX_ERROR` and logs a once-per-device diagnostic; clear `PyErr`; no abort/exit |
| Python `reset`/`unrealize` -> QEMU | these QEMU callbacks have no `Error **` return (`include/hw/core/qdev.h:94-96`; `hw/core/qdev.c:594-621`); catch, log and clear; teardown still proceeds; never abort |
| guest input -> Python | offset, size, data and `Attrs` are untrusted; core enforces `valid` sizes/alignment and converts rejected accesses to `MEMTX_DECODE_ERROR` (`system/memory.c:1343-1383,1408-1430,1458-1502`); shim adds overflow-safe bounds checks and returns `MEMTX_DECODE_ERROR`; returned read values are masked to `size` bytes |

Typed callback exceptions (proposed names):

```python
class PeripheralAccessError(Exception):
    result: int   # MemTxResult bits, e.g. memattrs MEMTX_ERROR

class PeripheralBusError(PeripheralAccessError):
    result = 0x1  # MEMTX_ERROR

class PeripheralDecodeError(PeripheralAccessError):
    result = 0x2  # MEMTX_DECODE_ERROR

class PeripheralAccessDenied(PeripheralAccessError):
    result = 0x4  # MEMTX_ACCESS_ERROR
```

Base `Peripheral.read`/`write` default to raising
`PeripheralDecodeError` so an unimplemented region is a decode error,
not silent success. The Python-side `MemoryAccessError` remains for
`Memory.read`/`Memory.write` raising when `address_space_*` returns a
nonzero result (`pyqemu/board.py:408-437`; `high-level-api.md:238`).

## 7. API sketch

### Python-facing API (proposed, not run)

```python
# in a future pyqemu peripheral module, re-exported by pyqemu.board
class Peripheral:
    REGIONS: tuple[MMIORegion, ...] = ()

    def realize(self) -> None:
        """Called once on the realize thread; must be rollback-safe."""

    def reset(self, kind: ResetKind) -> None:
        """Required override: restore Python-provided state to reset values."""
        raise NotImplementedError("Peripheral subclass must implement reset()")

    def read(self, region: int, offset: int, size: int, attrs: Attrs) -> int:
        raise PeripheralDecodeError()

    def write(self, region: int, offset: int, value: int, size: int,
              attrs: Attrs) -> None:
        raise PeripheralDecodeError()

    def unrealize(self) -> None:
        """Release Python-side resources; errors are logged, not raised."""


class Counter(Peripheral):
    REGIONS = (MMIORegion(name="regs", size=0x10,
                          valid=AccessSize(1, 4),
                          impl=AccessSize(1, 4)),)

    def __init__(self, start: int = 0):
        self.value = start

    def realize(self) -> None:
        self.value &= 0xFFFFFFFF

    def reset(self, kind: ResetKind) -> None:
        self.value = 0

    def read(self, region, offset, size, attrs):
        if offset == 0:
            return self.value
        raise PeripheralDecodeError(f"no register at {offset:#x}")

    def write(self, region, offset, value, size, attrs):
        if offset == 0:
            self.value = value
        else:
            raise PeripheralDecodeError(f"no register at {offset:#x}")

    def unrealize(self) -> None:
        pass


def build(m):
    dev = m.add_peripheral(
        Counter(start=7), name="counter0",
        base=0x4000_1000, priority=0)
    # or: dev = m.add_peripheral(PyPeripheral(Counter, start=7),
    #                           name="counter0")
    #     dev.mmio[0].map(0x4000_1000, priority=0)
    dev.irq_out[0].connect(other.gpio_in(0))
```

`Attrs` mirrors the `MemTxAttrs` fields (`secure`, `space`, `user`,
`memory`, `debug`, `requester_id`, `pid`, `address_type`,
`unspecified`; `include/exec/memattrs.h:25-71`). `PyPeripheral` is the
collector used by L3 overrides (`pyqemu-adoption-plan.md:272`);
`Machine.add_peripheral` is its in-hook form. `base=` is a convenience
for the common single-region, system-memory case; otherwise regions are
mapped through the U18 `Device.mmio[n].map()` API
(`pyqemu/board.py:642-682`). `Region` handles remain the U17 wrapper
by canonical QOM path (`high-level-api.md:103-131`).

### C/Cython boundary sketch (proposed, illustrative)

The C shim is fork-only and contains no CPython calls; its callback
table is implemented by the hand-written Cython wrapper (D11). It lives
with the extension's fork C helpers next to `pyqemu-board.c`
(`pyqemu/qemu/pyqemu-board.c:1-30`).

```c
/* pyqemu/qemu/pyqemu-peripheral.h (sketch) */
typedef struct PyqemuPeripheral PyqemuPeripheral;
typedef struct PyqemuRegion PyqemuRegion;

typedef struct PyqemuPeripheralOps {
    bool (*realize)(void *opaque, Error **errp);
    void (*unrealize)(void *opaque);
    void (*reset)(void *opaque, ResetType type);
    MemTxResult (*read)(void *opaque, unsigned region, hwaddr addr,
                        unsigned size, MemTxAttrs attrs, uint64_t *data);
    MemTxResult (*write)(void *opaque, unsigned region, hwaddr addr,
                         uint64_t data, unsigned size, MemTxAttrs attrs);
    bool (*accepts)(void *opaque, unsigned region, hwaddr addr,
                    unsigned size, bool is_write, MemTxAttrs attrs);
    void (*release)(void *opaque);   /* drop the Python binding once */
} PyqemuPeripheralOps;

struct PyqemuRegion {
    MemoryRegion mr;
    MemoryRegionOps ops;             /* per-region copy; outlives mr */
    PyqemuPeripheral *owner;
    unsigned index;
    uint64_t size;
};

struct PyqemuPeripheral {
    SysBusDevice parent_obj;
    const PyqemuPeripheralOps *ops;
    void *cb_opaque;                 /* opaque Cython binding handle */
    PyqemuRegion *regions;
    unsigned nregions;
    bool bound;
    bool realize_ok;
    bool released;
};

/* Callback entry: QEMU memory core holds the BQL (physmem.c). */
static MemTxResult pp_read_with_attrs(void *opaque, hwaddr addr,
                                      uint64_t *data, unsigned size,
                                      MemTxAttrs attrs)
{
    PyqemuRegion *r = opaque;
    PyqemuPeripheral *p = r->owner;

    if (!p->realize_ok || !p->bound ||
        addr > r->size || size > r->size - addr) {
        return MEMTX_DECODE_ERROR;
    }
    return p->ops->read(p->cb_opaque, r->index, addr, size, attrs, data);
}
/* pp_write_with_attrs, pp_accepts: same shape. */
```

Cython trampoline (the only place a Python exception is caught):

```cython
cdef MemTxResult _pp_read_cb(void *opaque, unsigned region, hwaddr addr,
                             unsigned size, MemTxAttrs attrs,
                             uint64_t *data) noexcept with gil:
    cdef _PeripheralBinding b = <_PeripheralBinding>...  # real code:
    # binding handle is a refcounted Cython object; see note below
    try:
        value = b.impl.read(region, addr, size, _attrs(attrs))
    except PeripheralAccessError as e:
        return e.result
    except BaseException:
        b.record_callback_error("read")   # log once, no C unwind
        return 0x1                         # MEMTX_ERROR
    data[0] = value & ((1 << (size * 8)) - 1)
    return 0                               # MEMTX_OK
```

The binding is not a bare pointer cast: the Cython wrapper owns one
reference to the Python instance and publishes a **refcounted binding**
whose lifetime is handed to the shim with `ops->release` called exactly
once (from unrealize/finalize). `realize` catches `BaseException`, sets
`*errp` through a non-variadic helper and returns false; `reset` catches
and logs; `unrealize` catches and logs then releases; `read`/`write`
return `MemTxResult`. `with gil` pairs with Cython's GIL release on
every return path. The shim's `DeviceClass.realize` asserts
`bql_locked()`, allocates the region array, calls `memory_region_init_io`
for each region and `sysbus_init_mmio`, then calls
`p->ops->realize`; its `unrealize` marks `realize_ok = false`, calls
`ops->unrealize` if it had succeeded, and releases the binding. Its
class init installs the `ResettableClass` hold phase
(`resettable_class_set_parent_phases`) and leaves `user_creatable`
false for the generic shim unless a concrete use is designed.

## 8. Mapping to downstream tasks

| Unit | Implements | Stated by this note |
|---|---|---|
| U27 | MemoryRegion bridge: `MMIORegion`/`AccessSize`/`Endian` validation, `MemoryRegionOps` with attrs variants, `valid`/`impl`, endianness, bounds checks, typed `MemTxResult`, system-memory and container mapping/unmapping, priority/overlap | sections 3 and 6; test split/rounding, endianness, overlap, decode/access errors, bounds |
| U28 | shim type (`pyqemu-peripheral`), bind/release, realize, resettable `hold` reset, unrealize/destroy/finalize, D26 rollback, second-instance survival | sections 2 and 4 |
| U29 | Cython trampolines, `with gil`/GIL pairing, `BaseException` barrier both directions, typed errors, BQL assertion, callback re-entry guard, no `error_fatal`/`error_abort` | sections 5 and 6 |
| U30 | runnable example and tests: counter-like peripheral in `Machine.local` hook; read/write/reset/destroy, error injection, second instance, ASan/UBSan run, callback-cost baseline for D4 | sections 4, 5 and 7 |

U27 and U28 share the shim/region structs; U29 defines the trampoline
boundary both use; U30 is the first integration and measurement gate.
No code lands before this note is reviewed.

## 9. Open questions for user review

These are choices D4/D11 do not settle; the recommended option is
shown, not silently chosen.

1. **D4 "main-loop-only" meaning.** Recommended: BQL-inline callbacks
   on whichever thread entered the memory core (always with the BQL
   held), no iothread, no BQL-free region. If the user means the literal
   main-loop thread only, a vCPU-to-main-loop MMIO marshal must be
   designed and measured before U27; state that requirement in D4's
   record.
2. **QOM property surface.** Recommended v0: none beyond standard
   `TYPE_DEVICE` properties; configuration via Python constructor.
   Confirm whether U30 or QMP/QOM tooling needs read-only properties
   added in realize, or a later per-class type.
3. **Callback shape and typed errors.** Recommended: attrs-only
   `read(region, offset, size, attrs) -> int` /
   `write(region, offset, value, size, attrs)` with
   `PeripheralAccessError` subclasses carrying `MemTxResult`; no
   separate convenience `.read`/`.write` pair in v0. Confirm names and
   whether returning `(value, MemTxResult)` is preferred to raising.
4. **`valid.accepts` and size defaults.** Recommended defaults
   `valid`/`impl` min 1, max 8, `unaligned=False`, with optional
   `accepts` exposed. Confirm the default maximum and whether `accepts`
   is in U27 or deferred.
5. **Container/address-space mapping scope.** Recommended: implement
   both system memory (existing U18 sysbus path) and explicit container
   mapping in U27; a non-sysbus peripheral base is deferred. Confirm if
   v0 should cut container mapping to system memory only.
6. **Runtime hot-plug/unplug.** Recommended: v0 construction-time only,
   matching U18's hook-only `Device.destroy()`; after machine-ready only
   `Machine.close()` tears down. Confirm whether hotplug is in E6 scope.
7. **Migration/snapshot of Python state.** Recommended: not in v0; no
   `VMStateDescription`, no serialization of Python state; record as
   debt/follow-up if snapshot or migration of a Python peripheral is
   required. Renode serialises scope variables (`renode-model.md:184-203`);
   QEMU needs an explicit VMState design, not scope copying.

## Pitfalls

- Do not register one QOM type per Python class; QOM types are
  process-global and registered once
  (`multi-instance-isolation.md:14-17`).
- An unrealized device left in the QOM tree aborts at machine-ready;
  `attach`/`add_peripheral` must unparent on failure
  (`pyqemu/board.py:1286-1297`; `high-level-api.md:451-468`).
- QEMU does not call `DeviceClass.unrealize` when `DeviceClass.realize`
  fails (`hw/core/qdev.c:528-533,643-644`); Python `realize` must be
  rollback-safe itself.
- Never call Python from `instance_init`: it may not fail and has no
  `Error **` (`include/hw/core/qdev.h:32-40`).
- Never let a Python exception cross a C callback; clear `PyErr` and
  convert on every path (`.agents/pitfalls.md:62-66`).
- Never hold the GIL and then wait for the BQL; the order is BQL then
  GIL (`high-level-api.md:225-227`).
- Do not use `memory_region_enable_lockless_io()` in v0: it breaks the
  BQL serialization that makes callbacks safe and introduces cross-thread
  concurrency with the GIL (`include/system/memory.h:2031-2039`).
- Do not call `error_fatal`/`error_abort`/`exit()` from Python-reachable
  code (`binding-boundary.md:223-227`).
- Do not free or replace a Python object while a guest mapping can call
  its region callbacks; unmap/disable before releasing the binding.
- Use `object_property_try_add()` (not deprecated `object_property_add()`
  with hard-coded `error_abort`) if properties are added later
  (`include/qom/object.h:1190-1230`).

## Verification

- This change is documentation only: `scripts/checkpatch.pl` is
  `skipped` (no C code), build/tests/sanitizers are `skipped` (no code
  or build changes), and the remaining gate is user review. The note
  was checked for path existence, line citations and internal links;
  `git diff --cached --check` is clean.
- No Python peripheral exists yet; every statement in sections 1-6
  labelled Proposed is design, not a test result.

## References

- `.agents/decisions.md` — D1 (`:128-142`), D4 (`:144-154`), D9
  (`:218-230`), D11 (`:80-89`), D17 (`:294-310`), D18 (`:312-323`),
  D20 (`:336-347`), D21 (`:349-357`), D23 (`:369-385`), D26/D27
  (`:426-455`)
- [`high-level-api.md`](high-level-api.md) — object model, ownership,
  errors, M1 hook
- [`binding-boundary.md`](binding-boundary.md) — module boundary,
  process model, wrapper duties
- [`renode-model.md`](renode-model.md) — Python peripheral behavioural
  reference and what not to adopt
- [`pyqemu-adoption-plan.md`](pyqemu-adoption-plan.md) — L1-L4 layering,
  Python peripheral boundary, M1/G1-G4
- [`multi-instance-isolation.md`](multi-instance-isolation.md) — D1
  consequences
- [`qemu-global-state.md`](qemu-global-state.md) — single-shot process
  and global state
- [`interconnect-protocol.md`](interconnect-protocol.md) — port model
  and QEMU endpoint
- `docs/devel/qom.rst`, `docs/devel/qdev-api.rst`, `docs/devel/memory.rst`,
  `docs/devel/reset.rst`, `docs/devel/rcu.rst`,
  `docs/devel/multiple-iothreads.rst`, `docs/devel/multi-thread-tcg.rst`
- `include/hw/core/qdev.h`, `include/system/memory.h`,
  `include/hw/core/sysbus.h`, `include/hw/core/resettable.h`,
  `include/exec/memattrs.h`, `include/qom/object.h`
- `hw/core/qdev.c`, `hw/core/sysbus.c`, `hw/core/machine.c`,
  `system/memory.c`, `system/physmem.c`
- `pyqemu/qemu/_qemu.pyx`, `pyqemu/qemu/pyqemu-board.c`,
  `pyqemu/board.py`
