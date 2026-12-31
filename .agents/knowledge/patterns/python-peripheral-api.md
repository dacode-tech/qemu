# Python peripheral API and execution model

Store: `qemu:U26` · Epic: E6 · Wave W14 · Decisions: D4 (signed
2026-12-07), D11, D1, D9, D17, D21, D18/D20/D23/D26 · Status: design
note; section 9 recommendations accepted by the user 2026-12-17
subject to heavy validation (`qemu:U221`), with findings `U224`-`U233`
folded into section 10; `qemu:U27` (MemoryRegion bridge), `U28`
(realize/reset/unrealize), `U29` (error and GIL boundary) and `U30`
(example, tests and callback-cost baseline) are implemented (section 10
implementation notes); `U230` (IRQ path) was resolved by the user's
2026-12-18 option B decision (no `irq_out` in v0), which D44 (signed
2026-12-21) supersedes: `qemu:U217` adds IRQ outputs with a deferred
commit and the G3 link ports (`LINK_PORTS`, section 10 U217 notes);
`U225` (`accepts`) remains open.  W4 additions (2026-12-25, section 10):
`PeripheralHandle.vtime_ns` (`qemu:U373`), the virtual-clock timer
facility with the D44 amendment (`qemu:U386`), the machine-ready
keep-timer rule (`qemu:U392`) and clock ports (`qemu:U393`).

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
user review, and section 10 records their 2026-12-17 resolutions and
the heavy validation findings folded into this note.

## Status convention

**Validated** bullets cite a source line or a signed decision in
`.agents/decisions.md`. **Proposed** bullets are this note's design;
section 10 records the 2026-12-17 Q1-Q7 resolutions and the heavy
validation findings `U224`-`U233`, which are folded into the body.
The U27 MMIO bridge, the U28 lifecycle, the U29 error/GIL boundary and
the U30 example, tests and callback-cost baseline are implemented
(section 10 implementation notes); `U230`'s IRQ path, resolved by the
user's 2026-12-18 option B decision, is superseded by D44 (U217: IRQ
outputs with a deferred commit, link ports); the remaining piece
(`U225` `accepts`) stays open.

## 1. Decision baseline and relation to the high-level API

**Validated:**

- D4: start with main-loop-only Python callbacks; measure before an
  iothread; free-threaded CPython and Cython `nogil` are an orthogonal
  later evaluation (`qemu:U76`), not a dependency; the wrapper layer
  owns lifetime and error conversion and no Python exception crosses a
  C callback (`.agents/decisions.md:144-157`). User direction confirmed
  2026-12-17: start with the recommended model and only add an iothread
  if measurement shows benefit.
- D11: generated `.pxd` stays raw; lifetime, `Error **` conversion, GIL
  and the no-`error_fatal`/`error_abort` rule live in the hand-written
  wrapper (`.agents/decisions.md:80-89`; `binding-boundary.md:218-230`).
- D21: in-process Python peripherals (G3) provide the first external
  ports; U26/U27 implement the API and MemoryRegion bridge
  (`.agents/decisions.md:355-363`). The D6 link's typed ports include
  `mmio`, `mem`, `gpio` and `irq`
  (`interconnect-protocol.md:130-137,234-240`); its QEMU endpoint is a
  Python peripheral (`interconnect-protocol.md:302-325`).
- D18: IR/DTS/SVD are construction-time only; the only Python on the
  runtime path is a Python peripheral (E6) and connector/medium
  communication (E8) (`.agents/decisions.md:318-329`;
  `pyqemu-adoption-plan.md:214-224`).
- D9: Renode is a behavioural reference only; no code is copied
  (`.agents/decisions.md:224-236`; `renode-model.md:235-241`).
- D1/D17/D23: one machine per process; per-target extension over a
  shared target-independent core; QOM's type table is process-global
  (`.agents/decisions.md:128-142,300-316,375-391`;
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
  `Device.mmio[n].map()`/`gpio_in` wiring
  (`pyqemu/board.py:617-871`; a Python peripheral's `irq_out` are its
  `IRQ_OUTPUTS` since U217/D44, which superseded U230 option B), and
  reset traversal: the machine
  registers the default sysbus as resettable
  (`hw/core/machine.c:1755-1766`), so devices on the sysbus tree are
  reset with the machine.
- Binding is per instance. `Machine.add_peripheral(obj, ...)` in
  `pyqemu.board`, inside `build(m)` only:
  1. Validate in Python before C: `obj` is a `Peripheral` instance;
     region specs are valid (non-empty names, `size > 0` and
     non-wrapping, `impl.unaligned` only with `valid.unaligned` because
     `memory_region_init_io` asserts that at `system/memory.c:1517`,
     callback overrides present; at most 32 regions because
     `sysbus_init_mmio` asserts `num_mmio < QDEV_MAX_MMIO` (32),
     `hw/core/sysbus.c:186`, `include/hw/core/sysbus.h:10`); name and
     map range are checked like `add_ram`/`MMIO.map`
     (`pyqemu/board.py:440-465,642-682,1196-1215`).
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
  `.props`, `.mmio`, `.gpio_in`, `.clock_in`, `.clock_out`, `.reset` and
  `.destroy` keep their U18 semantics and lifetime
  (`high-level-api.md:144-183`). U230 option B (no IRQ outputs in v0)
  is superseded by D44: since U217 a peripheral declares
  `IRQ_OUTPUTS`, `pyqemu-peripheral` calls `sysbus_init_irq` for them in
  realize, and they are `.irq_out[n]` (section 10, U217 notes).
  `PyPeripheral(MyClass)`
  is the binding descriptor the future IR/L3 override uses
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
  Adding Python-backed QOM properties was question Q2, now resolved
  (section 10: no QOM properties beyond `TYPE_DEVICE` in v0). If ever
  needed, prefer read-only properties added in `realize` with
  `object_property_try_add()` and a guarded getter trampoline; writable
  properties need a per-property safety proof like D27
  (`.agents/decisions.md:448-461`). Per-class QOM types with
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
    this idempotent. `instance_finalize` can run on the RCU thread with
    the BQL held and no GIL (`util/rcu.c:309`): the release path must
    take the GIL (`with gil`), must be a no-op after cleanup or
    interpreter finalization, and must never call Python without the
    GIL (section 10, U228). `qemu_cleanup()` does not unrealize or
    finalize devices (`system/runstate.c:1138-1183`, TODO at `:1182`),
    so after `Machine.close()` Python `unrealize()` never runs and a
    still-bound `PyObject *` leaks unless U28/U29 adds a close-time
    unbind (section 10, U229).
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
    NATIVE = 0       # legacy DEVICE_NATIVE_ENDIAN (not on opt-out targets)
    BIG = 1          # DEVICE_BIG_ENDIAN
    LITTLE = 2       # DEVICE_LITTLE_ENDIAN

@dataclass(frozen=True)
class MMIORegion:
    name: str
    size: int
    endian: Endian = Endian.LITTLE   # prefer explicit; NATIVE is legacy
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
  `DEVICE_NATIVE_ENDIAN` is a legacy API some targets opt out of
  (`include/system/memory.h:30-36`;
  `configs/targets/riscv64-linux-user.mak:11`): `Endian.NATIVE` cannot
  be relied on uniformly, so U27 prefers explicit `Endian.LITTLE` or
  requires `endian` (section 10, U232f).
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
  the core's decode-error path. `valid.accepts` is reachable without
  the BQL through `address_space_access_valid()` ->
  `memory_region_access_valid()` (`system/physmem.c:3681-3712`;
  `system/memory.c:1349-1356`): U27 defers `accepts` or, if kept,
  refuses `false` without calling Python when `!bql_locked()` (section
  10, Q4/U225).
- Each region owns a `MemoryRegionOps` copy and a per-region opaque
  context in the device allocation because endianness, `valid`, `impl`
  and the callback table differ per region; `memory_region_init_io`
  stores the pointer for the region's lifetime
  (`system/memory.c:1504-1520`), so the ops must outlive the
  `MemoryRegion`.
- Defaults resolved (section 10, Q4): `valid = AccessSize(1, 8,
  False)` and `impl = AccessSize(1, 8, False)`. Max 8 is a valid access
  size (`system/memory.c:1371`, `accel/tcg/cputlb.c:1906`,
  `system/physmem.c:3215-3239`); the core's zero-field default is 4
  (`system/memory.c:542-544`). A model that handles only 1/2/4-byte
  registers sets `valid.max=4` or `impl.max=4`; the core will split
  accesses accordingly (`docs/devel/memory.rst:355-361`).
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
  `memory_region_del_subregion()` directly. The wrapper must track
  every mapping it made, including a contained mapping: today
  `MMIO.map()` checks only `info['mapped']` (`pyqemu/board.py:667`)
  while `_sysbus_mmio_info()` reports both `mapped` (sysmem) and
  `contained` (`pyqemu/qemu/_qemu.pyx:1203-1210`); mapping an already
  contained region would hit `assert(!subregion->container)`
  (`system/memory.c:2523`), and `Device.destroy()` refuses contained
  regions (`pyqemu/board.py:926-933`). U27/U28 extend the wrapper and
  destroy/unmap to track contained mappings and resolve the container
  by path when unmapping (`pyqemu/board.py:786-787,940-943`).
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
  guard is per device (`mr->dev`), not per region, and returns
  `MEMTX_ACCESS_ERROR` on re-entrant IO to the same device unless
  disabled (`system/memory.c:546-557`; the
  `disable_reentrancy_guard` flag is at `include/system/memory.h:605-606`;
  device guard state is at `include/hw/core/qdev.h:291-295`); the
  Python shim must not set `disable_reentrancy_guard` (section 10,
  U232d).

## 4. Lifecycle

### Proposed phase contract

| Phase | Trigger | BQL / GIL | Python callback / rule |
|---|---|---|---|
| bind | `add_peripheral` before `qdev_realize` | held / held | no Python call in `instance_init`; Cython INCREFs the instance and stores the callback table |
| realize | shim `DeviceClass.realize` | held / held | initialize region MRs, `sysbus_init_mmio`, then `Peripheral.realize()`; a raise sets `Error **`, returns false, and does **not** get a QEMU `unrealize` call (`hw/core/qdev.c:528-533,643-644`) |
| map | after realize, in `add_peripheral` or `Device.mmio[n].map` | held / held | not mapped before realization; overlap validated first |
| MMIO | memory core dispatch | BQL held by core for `read`/`write`; GIL taken at boundary | `read`/`write`; `accepts` is also reachable off-BQL (`system/physmem.c:3681-3712`), deferred or guarded (section 10, Q4/U225) |
| reset | resettable `phases.hold` | held / held | check `realize_ok`, then `reset(kind)` restores model reset state; the IRQ levels it sets are committed after it (U217/D44); the timer is cancelled before `reset()` except at the first reset >= `PHASE_MACHINE_READY` (U392 keep_timer) |
| timer expiry (U386) | QEMU virtual-clock timer (BQL held) | held / taken | `timer_expired()` as a callback, not nested; IRQ levels, timer re-arm and clock changes committed after it; cancelled at reset (with the U392 exception), retire, unrealize and finalize |
| clock change (U393) | qdev clock propagation (BQL held) | held / taken | `clock_changed(name, hz)` as a callback inside the source's change, after the extension records `handle.clock_hz(name)`; what the callback sets is committed after it |
| link port | link reader/service thread (U217/D44) | taken by the hand-off / taken under the BQL | an mmio request dispatches to the region (read/write above); an irq/gpio event calls `link_event()` (with `applied_ns`, U301/D46); a `done` completion; all as callbacks with IRQ commit |
| sync proxy access (D71, U358) | the accessing thread (vCPU, monitor) | held on entry, released while waiting / never | a `sync=True` port's region: no Python on the accessor; the `link-<id>-sync-<n>` thread runs the link request (GIL, no BQL) and completes the C slot; a GIL holder or a callback is refused (MEMTX_ACCESS_ERROR) |
| unrealize | shim `DeviceClass.unrealize` or `device_unparent` | held / held | unmap/disable regions, `Peripheral.unrealize()`, release the Python ref exactly once |
| finalize | QOM finalization (may run on the RCU thread) | held / no GIL (`util/rcu.c:309`) | free shim arrays/regions; Python ref release is `with gil` and a no-op after cleanup/interpreter finalization (U228) |

### Realize and partial-realize failure

- `DeviceClass.realize` may fail and must be re-entrant
  (`include/hw/core/qdev.h:32-33`). The shim's own state changes
  (region allocation and `sysbus_init_mmio`) are owned by the device and
  freed at finalize if realize fails; no region is mapped before
  realize, so a failure has no guest-visible mapping to undo.
- `DeviceClass.realize` must fail (non-variadic `Error **`) when the
  shim is `!bound` or its regions are already initialized — direct
  `Device("pyqemu-peripheral")` creation or an unrealize -> realize
  sequence must not double-initialize (`hw/core/qdev.c:528`; section
  10, U232c). The `phases.hold` reset callback likewise checks
  `realize_ok` before calling Python.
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
  runs (`.agents/decisions.md:432-446`; `high-level-api.md:451-468`;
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
  Python `reset(kind)` callback is called in hold, where it restores
  local state. Driving outputs/IRQ reset levels conflicted with the
  no-QEMU-calls rule (section 5); U230 option B (no `irq_out` in v0,
  2026-12-18) was superseded by D44 (2026-12-21, U217): `reset()` sets
  pure-Python levels through `self.handle.set_irq()`, and the trampoline
  commits them with `qemu_set_irq()` when the hold callback returns, so
  callbacks still make no QEMU call. `ResetType` is
  mapped to a Python enum (`COLD`, `SNAPSHOT_LOAD`, `WAKEUP`,
  `S390_CPU_INITIAL`, `S390_CPU_NORMAL`); an unknown value maps to
  `COLD`. Reset never frees the Python object, regions or handles
  (`high-level-api.md:228`). `reset` is a required override on a
  `Peripheral` subclass (`add_peripheral` rejects a class that does not
  override it); it resets the model's Python-provided state to the
  values the model documents as power-on/reset values. A reset
  exception has no `Error **` channel: log it, clear it, and continue
  (section 6).

### Migration/snapshot (resolved Q7)

- A device with no `VMStateDescription` is silently skipped by
  savevm/migration; QEMU only blocks when a registered vmsd has
  `.unmigratable` (`migration/savevm.c:1324`; precedent
  `hw/ufs/ufs-sysbus.c:59`). The shim therefore sets its
  `DeviceClass.vmsd` to a static `VMStateDescription` with
  `.unmigratable = 1` so `qemu_savevm_state_blocked()` fails loudly.
  Python state is not serialized in v0 (section 10, Q7/U227).

### Read/write

- A guest access enters the shim's `read_with_attrs`/`write_with_attrs`
  with a region-relative offset and size already validated by the core
  (`system/memory.c:1408-1430,1458-1502`). The shim checks bounds and
  realized state, then calls Python with `(region_index, offset, size,
  attrs)`; a read returns an integer masked to `size` bytes, a write
  receives an integer masked to `size` bytes. No exception leaves the
  shim; errors become `MemTxResult` bits (`include/exec/memattrs.h:82-91`).
- **Debugger accesses (D91, U490):** a gdb endpoint (`gdb=`,
  `pyqemu-gdb.md`) reads and writes guest memory through
  `cpu_memory_rw_debug()` → `address_space_rw()`, so its `m`/`M`
  packets reach a peripheral's `read`/`write` on the main-loop thread,
  under the BQL, with `current_cpu == NULL` and, on Arm,
  `attrs.debug == True` (`target/arm/ptw.c` debug translation).  A
  register with a read side effect (a FIFO pop, clear-on-read status,
  an interrupt acknowledge) must check `attrs.debug` and only peek,
  and a write with `attrs.debug` should be treated as an inspection
  tool's: either apply it plainly or ignore it, never trigger guest
  protocol state (DMA, doorbells).  `tests/pyqemu/test_gdb.py`
  (`test_debug_attrs`, class `Peek`) proves an RSP read arrives with
  `attrs.debug` set and a guest read without it.  A host-side
  `Memory.read`/`View.read` with `Attrs(debug=True)` is the same case.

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
  release; the release path takes the GIL with `with gil` and is a
  no-op after cleanup/interpreter finalization (section 10, U228).
  `Device.destroy()` before machine-ready then allows a second
  Python peripheral instance in the same machine: state is per-instance,
  the QOM type is registered once and not mutated, and no module-global
  singleton is used.
- **Validated close limit (U229):** `qemu_cleanup()` has a TODO and does
  not unrealize or finalize devices (`system/runstate.c:1138-1183`,
  TODO at `:1182`): after `Machine.close()` Python `unrealize()` never
  runs and a still-bound shim leaks its `PyObject *`. U28/U29 must
  either document this lifetime rule or add a close-time unbind that
  releases the Python ref (and record which). U28 added the close-time
  unbind (`pyqemu_peripheral_close_all()`; section 10, U28 notes).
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
  (`docs/devel/multi-thread-tcg.rst:225-236`). Thus an MMIO read/write
  callback runs on the thread that performed the access — which may be
  a vCPU thread or the main-loop thread — with the BQL held.
  `valid.accepts` is the exception: `address_space_access_valid()` and
  `memory_region_access_valid()` can call it without the BQL
  (`system/physmem.c:3681-3712`; `system/memory.c:1349-1356`; section
  10, U225).
- `Machine.run()` releases the GIL around `qemu_main_loop()` so threads
  holding the BQL can take the GIL; the lock order is BQL then GIL
  (`pyqemu/qemu/_qemu.pyx:1468-1492`; `high-level-api.md:225-227`).
  Finding U224 (high): `_run_main_loop()` currently restores the GIL
  before calling `vm_stop()` (`pyqemu/qemu/_qemu.pyx:1491-1492`). On
  poweroff the main loop returns with vCPUs running
  (`system/runstate.c:1030-1042`); `vm_stop()` -> `pause_all_vcpus()`
  drops the BQL in `qemu_cond_wait()` (`system/cpus.c:600-601`) while
  the GIL is held, and a vCPU in an MMIO callback holds the BQL and
  waits for the GIL: deadlock. U29 must call `vm_stop()` with the GIL
  released and prove the lock order.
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
  entry that enters Python asserts the BQL is held and acquires the GIL
  for the duration of the Python call**, then releases the GIL before
  returning to QEMU. This covers realize/unrealize/reset (lifecycle
  thread holding the BQL) and read/write (accessing thread holding the
  BQL). `valid.accepts` is the exception reachable off-BQL (section 10,
  Q4/U225): deferred from U27, or if kept it refuses `false` without
  calling Python when `!bql_locked()`.
- This is the recommended reading of D4's "main-loop-only", resolved
  (section 10, Q1): callbacks run inline in QEMU's main-loop/BQL
  serialized world, with no iothread and no BQL-free region; the
  `accepts` exception above applies. Literal thread affinity (only the
  thread that runs `qemu_main_loop`) was the alternative:
  `system/physmem.c`
  invokes MMIO callbacks on the accessing vCPU thread under the BQL, so
  a literal rule requires marshalling those accesses to the main loop
  (bottom half/eventfd plus a vCPU wait and BQL handoff) — a new design
  with latency and deadlock tradeoffs that must be measured before
  adoption. `interconnect-protocol.md:323-325` already notes that a
  relayed MMIO read from a Python peripheral blocks the vCPU for one
  round trip and that G3 I/O integration with the main loop is decided
  in E6/U37.
- Because the BQL is held across every callback that enters Python,
  Python callbacks for all peripherals are mutually serialized and
  serialized against reset/unrealize in v0; the shim must not enable
  `lockless_io` (`include/system/memory.h:2031-2039`). If callbacks are
  entered from a thread where QEMU does not hold the BQL, the shim
  refuses without Python: log/return `MEMTX_ACCESS_ERROR` (or set an
  `Error **` for realize); for `accepts` return `false` when
  `!bql_locked()`.
- GIL mechanics: use `PyGILState_Ensure`/`PyGILState_Release` in C, or
  Cython `cdef ... noexcept with gil` trampolines (paired release on
  every path; `pyqemu/qemu/_qemu.pyx:1692-1701`). Acquisition is
  re-entrant when QEMU calls back on a thread already holding the GIL
  (for example `m.memory.read` during construction/tests, or the
  construction hook). Finding U233: a `noexcept with gil` trampoline
  (`pyqemu/qemu/_qemu.pyx:1692`) on a vCPU thread creates/destroys a
  `PyThreadState` per callback; U30's D4 callback-cost baseline must
  measure that cost (section 8). Never take the BQL while holding the
  GIL in a callback path; the order is always BQL then GIL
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
    `Memory`, `Region`, `Clock` or `Bus` wrappers. The `PeripheralHandle`
    (`self.handle`, U217/D44) is not an exception: its `set_irq`,
    `timer_mod_ns`/`timer_cancel` (U386, D44 amendment) and
    `set_clock` (U393) only set pure-Python state (committed by the
    trampoline after the callback), its `vtime_ns` is a value the
    extension read under the BQL (U373), and its link operations only
    queue work for the link service thread (no I/O and no clock read in
    the callback: the trampoline stamps a recorded event under the BQL
    afterwards);
  - create, realize, unmap, destroy or reset any device or region;
  - block on I/O, locks, threads, `time.sleep` or wait for the main loop;
    or call another QEMU entry point.
- The wrapper enforces this with a thread-local / binding-level
  `in_callback` flag (a high-level call from inside a callback raises
  `RuntimeError` before touching C). QEMU's own re-entrancy guard is
  per device (`mr->dev`, not per region) and rejects re-entrant IO to
  the same device with `MEMTX_ACCESS_ERROR` (`system/memory.c:546-557`;
  flag `include/system/memory.h:605-606`; guard state
  `include/hw/core/qdev.h:291-295`; section 10, U232d).
- Callbacks are short: they hold the BQL and the GIL, so a long callback
  stalls vCPUs and the main loop and blocks other Python callbacks. A
  peripheral that needs a long computation, blocking I/O or another
  thread must move it out of the callback model; deferring to an
  iothread is a later measured change.

### Moving to an iothread later

- D4 requires measurement before any iothread. U30's baseline must
  include the cost of `noexcept with gil` on a vCPU thread creating and
  destroying a `PyThreadState` per callback (U233;
  `pyqemu/qemu/_qemu.pyx:1692`). If measurement in U30 shows callback
  cost matters, the later step needs:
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
| Python `realize` raise -> QEMU | catch `BaseException`, turn it into a non-variadic error message on `Error **` (the `pyqemu_board_error` pattern, `pyqemu/qemu/pyqemu-board.c:138`, called at `pyqemu/qemu/_qemu.pyx:2035`), return false; no exception crosses C |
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

The trampoline clamps `PeripheralAccessError.result` to the known
`MemTxResult` bits 1..7 (0 or any other value -> `MEMTX_ERROR`), and
does conversion/masking inside the `try` so a non-int return cannot
silently yield `MEMTX_OK` in a `noexcept with gil` function (section
10, U232a). Base `Peripheral.read`/`write` default to raising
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
    # U217/D44 (superseding U230 option B): a class with
    # IRQ_OUTPUTS = n gets dev.irq_out[0..n-1]; callbacks call
    # self.handle.set_irq(i, level), committed after they return.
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

/* Callback entry: read/write hold the BQL (physmem.c); accepts does not
 * necessarily (U225). */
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
/* pp_write_with_attrs: same shape.  pp_accepts must not call Python when
 * !bql_locked(): return false without entering Python (U225). */
```

Cython trampoline (the only place a Python exception is caught):

```cython
cdef MemTxResult _pp_read_cb(void *opaque, unsigned region, hwaddr addr,
                             unsigned size, MemTxAttrs attrs,
                             uint64_t *data) noexcept with gil:
    cdef _PeripheralBinding b = <_PeripheralBinding>...  # real code:
    # binding handle is a refcounted Cython object; see note below
    cdef int result
    try:
        value = b.impl.read(region, addr, size, _attrs(attrs))
        data[0] = value & ((1 << (size * 8)) - 1)
    except PeripheralAccessError as e:
        result = e.result
        return result if 1 <= result <= 7 else 0x1
    except BaseException:
        b.record_callback_error("read")   # log once, no C unwind
        return 0x1                         # MEMTX_ERROR
    return 0                               # MEMTX_OK
```

Masking and conversion are inside the `try`; `PeripheralAccessError.result`
is clamped to 1..7, with 0/out-of-range mapped to `MEMTX_ERROR`, because
a non-int return in a `noexcept with gil` function would otherwise
return `MEMTX_OK` (section 10, U232a).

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
`p->ops->realize`; `realize` rejects `!p->bound` or already-initialized
regions (section 10, U232c; `hw/core/qdev.c:528`). Its `unrealize`
marks `realize_ok = false`, calls `ops->unrealize` if it had succeeded,
and releases the binding (`with gil`; no-op after cleanup/interpreter
finalization, U228). Its class init installs the `ResettableClass`
hold phase (`resettable_class_set_parent_phases`), sets
`dc->hotpluggable = false` explicitly (`TYPE_DEVICE` defaults true,
`hw/core/qdev.c:775`; an after-ready add sets `hotplugged`,
`hw/core/qdev.c:667-670`), assigns the unmigratable vmsd (Q7/U227),
and leaves `user_creatable` false for the generic shim unless a
concrete use is designed.

## 8. Mapping to downstream tasks

| Unit | Implements | Stated by this note |
|---|---|---|
| U27 | MemoryRegion bridge: `MMIORegion`/`AccessSize`/`Endian` validation, `MemoryRegionOps` with attrs variants, `valid`/`impl`, endianness (explicit `LITTLE`/required; legacy `NATIVE` opt-out), bounds checks, typed/clamped `MemTxResult`, `accepts` deferred or guarded off-BQL, system-memory and container mapping/unmapping with `contained` tracking, container resolved by path, priority/overlap | sections 3, 6 and 10; test split/rounding, endianness, overlap, decode/access errors, bounds, off-BQL `accepts` guard, contained unmap |
| U28 | shim type (`pyqemu-peripheral`), bind/release, realize (reject `!bound`/already-initialized), resettable `hold` reset (check `realize_ok`), unmigratable vmsd, explicit `hotpluggable=false`, unrealize/destroy/finalize, finalize release `with gil`/post-cleanup no-op, close-time unbind decision (U229), D26 rollback, second-instance survival, max-32 region check | sections 2, 4 and 10 |
| U29 | Cython trampolines, `with gil`/GIL pairing, `BaseException` barrier both directions, typed/clamped errors, BQL assertion, callback re-entry guard, `vm_stop` with GIL released (U224), `accepts` guard/off-BQL rule, IRQ path resolved as no IRQ helper or `irq_out` for Python peripherals in v0 (U230 option B), no `error_fatal`/`error_abort` | sections 5, 6 and 10 |
| U30 | runnable example and tests: counter-like peripheral in `Machine.local` hook (no `irq_out` in v0; U230 resolved option B), read/write/reset/destroy, error injection/clamping, second instance, ASan/UBSan run, callback-cost baseline for D4 including `noexcept with gil` `PyThreadState` cost (U233) | sections 4, 5, 7 and 10 |

U27 and U28 share the shim/region structs; U29 defines the trampoline
boundary both use; U30 is the first integration and measurement gate.
The note was reviewed on 2026-12-17; U27-U30 implement the resolved
constraints in section 10.

## 9. Open questions for user review (resolved 2026-12-17)

These are choices D4/D11 do not settle. The user reviewed them on
2026-12-17 and took the seven recommendations as recommended, subject
to heavy validation; the Q1-Q7 resolutions and findings `U224`-`U233`
are in section 10. The options below remain as rationale and are marked
resolved.

1. **D4 "main-loop-only" meaning.** Recommended: BQL-inline callbacks
   on whichever thread entered the memory core (with the BQL held,
   except `accepts` below), no iothread, no BQL-free region. If the
   user means the literal main-loop thread only, a vCPU-to-main-loop
   MMIO marshal must be designed and measured before U27; state that
   requirement in D4's record. Resolved (section 10): BQL-inline
   callbacks on the accessing thread with the BQL held, no iothread,
   no BQL-free region; accepts is the exception (U225).
2. **QOM property surface.** Recommended v0: none beyond standard
   `TYPE_DEVICE` properties; configuration via Python constructor.
   Confirm whether U30 or QMP/QOM tooling needs read-only properties
   added in realize, or a later per-class type. Resolved (section 10):
   no QOM properties beyond `TYPE_DEVICE`; R2 is sound.
3. **Callback shape and typed errors.** Recommended: attrs-only
   `read(region, offset, size, attrs) -> int` /
   `write(region, offset, value, size, attrs)` with
   `PeripheralAccessError` subclasses carrying `MemTxResult`; no
   separate convenience `.read`/`.write` pair in v0. Confirm names and
   whether returning `(value, MemTxResult)` is preferred to raising.
   Resolved (section 10): attrs-only callbacks and typed
   `PeripheralAccessError` carrying `MemTxResult` bits; R3 as API is
   sound.
4. **`valid.accepts` and size defaults.** Recommended defaults
   `valid`/`impl` min 1, max 8, `unaligned=False`, with optional
   `accepts` exposed. Confirm the default maximum and whether `accepts`
   is in U27 or deferred. Resolved as amended (section 10): defaults min
   1, max 8, `unaligned=False`; `accepts` is reachable off-BQL via
   `address_space_access_valid()` (`system/physmem.c:3681-3712`), so
   defer it from U27 or, if kept, refuse `false` without calling Python
   when `!bql_locked()`.
5. **Container/address-space mapping scope.** Recommended: implement
   both system memory (existing U18 sysbus path) and explicit container
   mapping in U27; a non-sysbus peripheral base is deferred. Confirm if
   v0 should cut container mapping to system memory only. Resolved as
   amended (section 10): both system memory and explicit container
   mapping, with `contained` tracking, destroy/unmap extension, and the
   container resolved by path when unmapping (U226).
6. **Runtime hot-plug/unplug.** Recommended: v0 construction-time only,
   matching U18's hook-only `Device.destroy()`; after machine-ready only
   `Machine.close()` tears down. Confirm whether hotplug is in E6 scope.
   Resolved (section 10): construction-time only plus explicit
   `dc->hotpluggable = false` (U232b); R6 is sound.
7. **Migration/snapshot of Python state.** Recommended: not in v0; no
   `VMStateDescription`, no serialization of Python state; record as
   debt/follow-up if snapshot or migration of a Python peripheral is
   required. Renode serialises scope variables (`renode-model.md:184-203`);
   QEMU needs an explicit VMState design, not scope copying. Resolved as
   amended (section 10): no Python-state serialization in v0, but
   register an unmigratable `VMStateDescription` so savevm/migration
   fails loudly instead of silently skipping the device (U227).

## 10. Resolutions and validation (user, 2026-12-17)

The user reviewed the seven section 9 recommendations on 2026-12-17
and took them as recommended, subject to the heavy validation
(`qemu:U221`) result, and then asked to fold validation findings
`U224`-`U233` into this note. The option comparisons in section 9
remain as rationale. Verdict: R2 (QOM property surface), R3 as API
(attrs-only callback shape / `MemTxResult` bits) and R6 (hook-only
destroy) are sound; R1/R4, R5 and R7 were amended.

1. **Q1 — BQL-inline callbacks (R1, amended).** Callbacks run inline
   on the accessing thread with the BQL held, no iothread and no
   BQL-free region, with the `valid.accepts` exception below.
2. **Q2 — QOM property surface (R2, sound).** No QOM properties beyond
   `TYPE_DEVICE` in v0.
3. **Q3 — callback shape and error type (R3 as API, sound).**
   Attrs-only callbacks and typed `PeripheralAccessError` carrying
   `MemTxResult` bits.
4. **Q4 — `valid.accepts` and size defaults (R1/R4, amended).**
   Defaults min 1, max 8, `unaligned=False`; max 8 is valid
   (`system/memory.c:1371`, `accel/tcg/cputlb.c:1906`,
   `system/physmem.c:3215-3239`), while the core's zero-field default
   is 4 (`system/memory.c:542-544`). `valid.accepts` is reachable off
   the BQL via `address_space_access_valid()`
   (`system/physmem.c:3681-3712`, through `memory_region_access_valid()`,
   `system/memory.c:1349-1356`): defer `accepts` from U27, or if kept
   refuse `false` without calling Python when `!bql_locked()`. This
   corrects the note's earlier blanket claim that every callback entry
   holds the BQL, which is wrong for accepts.
5. **Q5 — container mapping (R5, amended).** Both system memory and
   explicit container mapping, with `contained` mapping tracking in the
   wrapper, extended destroy/unmap, and the container resolved by path
   when unmapping (U226).
6. **Q6 — runtime hot-plug/unplug (R6, sound).** Construction-time
   only, plus explicit `dc->hotpluggable = false` (U232b).
7. **Q7 — migration/snapshot (R7, amended).** No Python-state
   serialization in v0, but register an unmigratable
   `VMStateDescription` (U227).

### Validation findings folded into the body

- **U224 (high) — GIL before `vm_stop()`.** `_run_main_loop()` restores
  the GIL before `vm_stop()` (`pyqemu/qemu/_qemu.pyx:1491-1492`); on
  poweroff the main loop returns with vCPUs running
  (`system/runstate.c:1030-1042`), and `pause_all_vcpus()` drops the
  BQL in `qemu_cond_wait()` (`system/cpus.c:600-601`) while the GIL is
  held; a vCPU in an MMIO callback holds the BQL and waits for the GIL,
  deadlocking. U29 must call `vm_stop()` with the GIL released and
  prove the lock order (section 5).
- **U225 — `accepts` off-BQL.** See Q4; also sections 3 and 5.
- **U226 — container mapping.** `MMIO.map()` checks only `mapped`
  (`pyqemu/board.py:667`); `_sysbus_mmio_info()` exposes both `mapped`
  (sysmem) and `contained` (`pyqemu/qemu/_qemu.pyx:1203-1210`); a
  contained region remap would hit `assert(!subregion->container)`
  (`system/memory.c:2523`); `Device.destroy()` refuses contained
  regions (`pyqemu/board.py:926-933`). U27/U28 must track contained
  mappings, extend destroy/unmap, and resolve the container by path
  when unmapping (section 3).
- **U227 — migration safety.** A device with no `VMStateDescription`
  is silently skipped by savevm/migration; register a
  `VMStateDescription` with `.unmigratable = 1`
  (`migration/savevm.c:1324`; precedent `hw/ufs/ufs-sysbus.c:59`) so
  `qemu_savevm_state_blocked()` fails loudly (section 4).
- **U228 — finalize on the RCU thread.** Finalize can run on the RCU
  thread with the BQL held and no GIL (`util/rcu.c:309`); the lifecycle
  table's "GIL held" was wrong. The Python ref release path is
  `with gil` and a no-op after cleanup/interpreter finalization; never
  call Python without the GIL (sections 2 and 4).
- **U229 — close does not unrealize.** `qemu_cleanup()` has a TODO and
  does not unrealize or finalize devices
  (`system/runstate.c:1138-1183`, TODO at `:1182`); after
  `Machine.close()` Python `unrealize()` never runs and the binding
  leaks. U28/U29 must document this or add a close-time unbind that
  releases the Python ref and record the lifetime rule (section 4).
- **U230 — IRQ path contradiction (resolved 2026-12-18, option B).**
  Historical finding: the example used `irq_out[0]`, but the shim never
  calls `sysbus_init_irq` and the wrapper cannot set IRQs; the callback
  rules forbid QEMU calls while reset hold was said to drive IRQ levels.
  Alternatives considered: U28/U30 must choose an allowed IRQ path (e.g.
  a Cython `qemu_set_irq` helper marked `noexcept with gil`, plus shim
  `sysbus_init_irq` outputs) or drop `irq_out` from v0; the example
  omits `irq_out` until chosen. Resolution: the user chose option B on
  2026-12-18 — a Python `Peripheral`-hosted device has no IRQ outputs
  and no IRQ path in v0; `pyqemu-peripheral` does not call
  `sysbus_init_irq`, there is no Python IRQ-set helper, and the
  callback rule stays strict (no QEMU/QOM/memory/wrapper calls, no IRQ
  helper exception, reset does not drive IRQ levels). `Device.irq_out`
  remains for existing C qdev/sysbus devices; a Python peripheral cannot
  expose `irq_out` in v0. Revisit the IRQ path when an IRQ-producing
  Python peripheral or U217 needs it; no code change was in scope for
  this decision (sections 4, 5 and 7). **Superseded by D44 (user,
  2026-12-21):** U217 implements IRQ outputs with a deferred commit
  (U217 notes below).
- **U231 — MMIO region count.** `sysbus_init_mmio()` asserts
  `num_mmio < QDEV_MAX_MMIO` (32) (`hw/core/sysbus.c:186`,
  `include/hw/core/sysbus.h:10`); `add_peripheral` rejects more than 32
  regions before C (section 2).
- **U232 (low) — corrections.** (a) R3 Cython snippet masks/converts
  inside the `try` and clamps `e.result` to 1..7 (0 -> `MEMTX_ERROR`)
  (sections 6 and 7); (b) set `dc->hotpluggable = false` explicitly
  (`hw/core/qdev.c:667-670,775`); (c) realize fails when `!bound` or
  regions are already initialized, and reset hold checks `realize_ok`
  (`hw/core/qdev.c:528`); (d) the re-entrancy guard is per device
  (`mr->dev`), flag `include/system/memory.h:605-606` not
  `include/hw/core/qdev.h:291-295`, and the "same region" wording is
  corrected; (e) `pyqemu_board_error` is
  `pyqemu/qemu/pyqemu-board.c:138` / `pyqemu/qemu/_qemu.pyx:2035`, not
  `pyqemu/qemu/_qemu.pyx:399-410`; (f) `Endian.NATIVE` is a legacy API
  some targets opt out of
  (`configs/targets/riscv64-linux-user.mak:11`); prefer explicit
  `LITTLE` or require `endian`.
- **U233 — `PyThreadState` cost.** A `noexcept with gil` trampoline
  (`pyqemu/qemu/_qemu.pyx:1692`) on a vCPU thread creates/destroys a
  `PyThreadState` per callback; U30's D4 callback-cost baseline must
  measure it (sections 5 and 8).

### U27 implementation notes (2026-12-17)

`qemu:U27` implements the MMIO bridge slice in `pyqemu/peripheral.py`,
`pyqemu/qemu/pyqemu-peripheral.c/.h`, `pyqemu/qemu/_qemu.pyx` and
`pyqemu/board.py`; tests are `tests/pyqemu/test_peripheral.py` (10
scenarios, also meson `pyqemu-peripheral-<target>`).

- `accepts` is deferred: `valid.accepts` is not installed and
  `MMIORegion(accepts=...)` raises `ValueError`
  (`pyqemu/peripheral.py:188-191`; U225).
- `Endian.NATIVE` is refused and `Endian.LITTLE` is the default
  (`pyqemu/peripheral.py:174-177`). A `BIG` region additionally needs
  `impl.min <= valid.min` (`pyqemu/peripheral.py:185-187`,
  `pyqemu/qemu/pyqemu-peripheral.c:198-201`): QEMU's
  `access_with_adjusted_size()` computes the big-endian shift as
  `(size - access_size - i) * 8`, which is negative when
  `access_size > size`, and every access has size >= `valid.min`.
- The core may round a legal access up to `impl.min`; if that crosses
  the region end the shim's bounds check returns `MEMTX_DECODE_ERROR`
  (for example a 1-byte access in the last word when `impl.min=4`,
  `valid.min=1`). Choose `impl.min` or the region size accordingly
  (`pyqemu/qemu/pyqemu-peripheral.c:111-116`).
- `MMIO.map(container=...)` tracks contained mappings by container
  path, `unmap()` resolves the container by path, and `destroy()` only
  unmaps mappings this wrapper made; alias containers and the system
  memory are refused (`pyqemu/board.py:692-795,1007-1091`; U226).
  `add_peripheral()` pre-validates name, region specs, the 32-region
  cap and the `base=` mapping, and cleans up a failed bind/attach/map
  (`pyqemu/board.py:1443-1565`).
- Still U28/U29/U30: Python realize/reset/unrealize callbacks,
  resettable hold, unmigratable vmsd, `hotpluggable=false`,
  finalize-time release (U228), close-time unbind (U229), `vm_stop` GIL
  release (U224), the callback re-entry guard and a direct test of the
  `!bql_locked()` refusal. The IRQ path (U230) was later resolved by the
  user's 2026-12-18 option B decision: Python peripherals have no
  `irq_out` or IRQ path in v0.

### U28 implementation notes (2026-12-17)

`qemu:U28` implements the lifecycle in `pyqemu/qemu/pyqemu-peripheral.c/.h`,
`pyqemu/qemu/_qemu.pyx`, `pyqemu/peripheral.py` and `pyqemu/board.py`;
tests are `tests/pyqemu/test_peripheral.py` (15 scenarios, five new:
`test_realize_reset_and_close`, `test_destroy_rerealize_and_second_instance`,
`test_failed_realize`, `test_failed_construction_close`,
`test_discard_cleanup_error`).

- **Callback table.** `PyqemuPeripheralOps` gains `realize(opaque,
  Error **)`, `reset(opaque, kind)` and `unrealize(opaque)`; bind
  refuses a table without them. The Cython trampolines are
  `noexcept with gil` and catch `BaseException`; a realize raise becomes
  `Error **` through `pyqemu_board_error` with the message
  `<Class>.realize() raised <Exc>: <msg>` (`pyqemu/qemu/_qemu.pyx:1918-1964`).
  Realize, reset and unrealize errors are counted on the binding and
  each is written to stderr (access errors stay once per binding).
- **Realize** (`pyqemu/qemu/pyqemu-peripheral.c:430-481`) refuses
  `!bound`, released (distinct message: a realize after an unrealize,
  unbind or close) and already-initialized regions; it initializes the
  regions, then calls Python `realize()`. On a raise it returns the
  error with `realize_ok` false and the regions left initialized, so the
  device is never realized again and QEMU calls no unrealize. Inside
  the hook this stays D26: `attach()` poisons and unparents, then
  `_discard_peripheral()` unbinds (the binding is released, Python
  `unrealize()` is not called), and `Machine.local` raises
  `ConstructionError`. Unbind is now allowed on a device whose realize
  failed (regions initialized, not realized).
- **Reset** is `phases.hold` installed with
  `resettable_class_set_parent_phases()` and the parent hold chained
  (`PyqemuPeripheralClass.parent_phases`, set once in class init;
  `pyqemu/qemu/pyqemu-peripheral.c:507-538,608`). `ResetType` maps to
  `pyqemu.peripheral.ResetType` (`COLD`=0 .. `S390_CPU_NORMAL`=4); an
  unknown QEMU type is `COLD` (`pp_reset_kind()`). Python `reset()` runs
  only while `realize_ok` and with the BQL; a raise is logged and
  dropped. No IRQ is driven; U230 was later resolved by the user's
  2026-12-18 option B decision (Python peripherals have no `irq_out` or
  IRQ path in v0). The machine-ready reset
  of `qdev_machine_creation_done()` (`hw/core/machine.c:1787`) now calls
  every peripheral's `reset(COLD)` during construction, after `build`;
  it also runs when the hook failed (the hook's error is taken after
  machine-ready, D28), reaching every peripheral whose realize
  succeeded (`test_failed_construction_close`).
- **Unrealize** clears `realize_ok`, unmaps defensively, calls Python
  `unrealize()` only if realize had succeeded, then releases the binding
  once (`pp_release()`, `pyqemu/qemu/pyqemu-peripheral.c:287-319,483-505`).
  `pp_release()` is re-entrant: it sets `released` and takes the opaque
  before calling Python `unrealize()`, so a release reached from inside
  it (an unbind, say) is a no-op and `ops->release` runs once, with the
  saved opaque (re-entrant unbind tested in
  `test_destroy_rerealize_and_second_instance`).
  A failure after `DeviceClass.realize` in `device_set_realized()` takes
  the same path; that path is not covered by a test (no failure after
  realize can be injected without QEMU changes).
- **Finalize** releases a binding still held (bound, never realized or
  realize failed, never unbound). The release trampoline is `nogil`: it
  returns without touching Python (the binding leaks) once QEMU was
  cleaned up, `Py_IsInitialized()` is false or the interpreter is
  finalizing (`Py_IsFinalizing()`, `_Py_IsFinalizing()` before 3.13),
  and otherwise takes the GIL itself (`pyqemu/qemu/_qemu.pyx:2020-2039`;
  U228). `test_failed_realize` drives a finalize on the RCU thread
  (`_drain_call_rcu()` drops the bus's reference) and sees the binding
  released there.
- **U229: close-time unbind, implemented.** `_Construction.close()`
  calls `pyqemu_peripheral_close_all()` right before `qemu_cleanup()`
  (`pyqemu/qemu/_qemu.pyx:2514-2519`,
  `pyqemu/qemu/pyqemu-peripheral.c:343-378`): it walks the whole QOM
  tree from the root without calling Python, collecting an
  `object_ref`'d snapshot of every `pyqemu-peripheral`; then each one in
  the snapshot stops dispatching, gets Python `unrealize()` if its
  realize succeeded, has its binding released, and is unreferenced. A
  Python finalizer run by the release cannot change the tree under the
  walk. The devices stay realized in QEMU (no qdev
  unrealize at close: `qemu_cleanup()` keeps its own order). It runs on
  every teardown path, including a failed construction (tested:
  `test_failed_construction_close`), and it does not depend on the
  `Device` wrapper still existing. `Device.close()` drops the wrapper's
  `_peripheral`/`_binding`, so a wrapper kept past `Machine.close()`
  does not keep the instance alive (tested in
  `test_realize_reset_and_close`). Chosen over
  "document only" because the leak is otherwise per peripheral and the
  Python `unrealize()` contract would silently not hold at the normal
  end of a machine. A peripheral that is not in the QOM tree (unparented
  and still referenced elsewhere) is released at finalize instead; a
  process that exits without `Machine.close()` leaks the binding.
- **U227/U232b.** `dc->vmsd` is a static
  `VMStateDescription{.unmigratable = 1}` and `dc->hotpluggable = false`
  (`pyqemu/qemu/pyqemu-peripheral.c:589-606`). The test helper
  `_savevm_blocked()` (`qemu_savevm_state_blocked()`) reports
  "State blocked by non-migratable device ..." while a peripheral is
  realized and `None` after its unrealize.
- **U238.** `pyqemu_peripheral_unbind()` errors only for a device that
  is realized now; a device unrealized already (binding released) or
  never bound is "nothing to release" (true).
- **U237.** `_discard_peripheral(dev, exc)` attempts destroy, or unbind
  then close, separately; each failure is written to stderr and added
  to the original exception with `add_note()`; the original is raised
  unchanged. If the unbind fails, closing the wrapper lets the device's
  finalize release the binding (`pyqemu/board.py:1531-1575`).
- **U231** stays at `add_peripheral` (`_regions()`), and the shim's own
  `QDEV_MAX_MMIO` check stays in bind and realize.
- **Test helpers** (private, for tests): `_peripheral_reset(dev, type)`
  (`resettable_reset()` with any `ResetType` value) and
  `_savevm_blocked()` (`pyqemu/qemu/_qemu.pyx:2184-2206`).
- **Deviation:** the reset enum is named `ResetType` (QEMU's name, as
  U28's scope says), not the sketch's `ResetKind`; `Peripheral.realize()`
  and `unrealize()` default to doing nothing.
- Still open at U28: U224 (`vm_stop()` with the GIL), U225 (`accepts`),
  the callback re-entry guard (U29), U30's example and cost baseline;
  U230 (IRQ path) was later resolved by the user's 2026-12-18 option B
  decision.

### U29 implementation notes (2026-12-18)

`qemu:U29` implements the error and GIL boundary in
`pyqemu/qemu/_qemu.pyx`, `pyqemu/qemu/pyqemu-peripheral.c/.h`,
`pyqemu/peripheral.py` and `pyqemu/board.py`; tests are
`tests/pyqemu/test_peripheral.py` (20 scenarios, five new).

- **Trampoline boundary.** `_pp_read_cb`/`_pp_write_cb`/`_pp_realize_cb`/
  `_pp_reset_cb`/`_pp_unrealize_cb` check `bql_locked()` before entering
  Python: read/write return `MEMTX_ACCESS_ERROR`, realize fails with
  `Error **`, reset/unrealize skip Python and teardown still proceeds
  (`pyqemu/qemu/_qemu.pyx:2090-2142`; the shim checks too, at
  `pyqemu/qemu/pyqemu-peripheral.c:153,175,548`). The bodies
  (`_PeripheralBinding._read/_write/_realize/_reset/_unrealize`,
  `pyqemu/qemu/_qemu.pyx:1988-2036`) catch `BaseException`, so no
  traceback unwinds through C. `PeripheralAccessError.result` is clamped
  to bits 1..7, 0 or another value -> `MEMTX_ERROR`
  (`pyqemu/qemu/_qemu.pyx:2058-2083`); a non-int read is `MEMTX_ERROR`
  (`pyqemu/qemu/_qemu.pyx:1990-2000`). No Python error path calls
  `error_fatal`/`error_abort`/`abort`/`exit`.
- **Callback re-entry guard.** `pyqemu_pp_depth` is a `__thread unsigned`
  counter (`pyqemu/qemu/_qemu.pyx:291-297`), incremented/decremented
  around each trampoline body (`pyqemu/qemu/_qemu.pyx:2096-2142`);
  `_in_peripheral_callback()` exposes it
  (`pyqemu/qemu/_qemu.pyx:2404-2411`). `pyqemu.board` checks it through
  `Machine._check_callback()` (`pyqemu/board.py:1227-1239`) at entry of
  `run()` (`:1721`), `close()` (`:1739`), `_teardown()` (`:1755`),
  `_check_thread()` (`:1748`) and `_Wrapper.close()` (`:320`), before
  any state mutation or C call; `Machine._ext` (`:1215-1225`) is the
  per-use backstop. Refused calls raise `RuntimeError` and change
  nothing (tested); pure Python attributes stay usable. The private
  low-level extension and `SpawnedMachine` (QMP I/O,
  `pyqemu/board.py:1831`) are not guarded.
- **U224.** `_run_main_loop()` releases the GIL before `vm_start()` and
  retakes it after `vm_stop()` (not before), covering the whole window
  vCPUs may run (`pyqemu/qemu/_qemu.pyx:1629-1644`). Verified with the
  test reproducer: the old order deadlocked 3/3 runs, the fixed order
  passed 5/5 (and 20/20 later).
- **U240.** `_pp_release_cb` drops the binding immediately only on a
  thread already holding the GIL
  (`pyqemu_py_tstate() != NULL and PyGILState_Check()`), else defers
  with `Py_AddPendingCall(_pp_release_with_gil, opaque)`
  (`pyqemu/qemu/_qemu.pyx:2145-2174`); `_drain_call_rcu(_hold_gil=...)`
  calls `Py_MakePendingCalls()` so tests observe the drop
  (`pyqemu/qemu/_qemu.pyx:1469-1492`). The lock-order proof is in
  `pyqemu/qemu/_qemu.pyx:1915-1948`: the U224 fix alone is insufficient
  because the main thread does wait for the BQL while holding the GIL in
  QEMU calls that drop it; with the deferred release, outside `run()`
  no thread holds the BQL while waiting for the GIL, and inside `run()`
  the main thread holds no GIL. Caveats: `Py_AddPendingCall` runs on
  the interpreter's main thread with the GIL but not the BQL; a machine
  built on a non-main thread is not handled (documented at
  `pyqemu/qemu/_qemu.pyx:1940-1948`; `Machine.local` unchanged); a full
  pending-call queue leaks the binding rather than waiting for the GIL
  (`pyqemu/qemu/_qemu.pyx:2152-2153`); stale interpreter/QEMU cleanup
  leaks as before (`pyqemu/qemu/_qemu.pyx:2158-2159`).
  `_drain_call_rcu(_hold_gil=True)` is a test-only inversion reproducer;
  `_peripheral_dispatch_without_bql()`
  (`pyqemu/qemu/_qemu.pyx:2365-2401`) plus
  `pyqemu_peripheral_dispatch(..., without_bql, ...)`
  (`pyqemu/qemu/pyqemu-peripheral.h:159`;
  `pyqemu/qemu/pyqemu-peripheral.c:395-442`) is a test-only off-BQL
  helper in the fork-only header/Cython.
- **Tests.** `tests/pyqemu/test_peripheral.py` now has 20 scenarios (was
  15); added `test_reentrant_access_and_callback_guard` (`:1184`),
  `test_off_bql_access_and_realize_guard` (`:1291`),
  `test_vm_stop_with_vcpu_in_callback` (`:1345`),
  `test_refused_calls_change_nothing` (`:1408`) and
  `test_rcu_finalize_with_gil_held` (`:1478`).
  `tests/pyqemu/peripheral_build.py` adds `Probe`/`Count` and
  `SPIN_PROGRAM` (`:33,263,301`). Re-entrant access (direct or flat
  view) and off-BQL access both yield `MEMTX_ACCESS_ERROR` without
  Python entry; a Python raise in realize gives
  `RealizeError`/`ConstructionError`; wrapper calls inside callbacks
  raise `RuntimeError` with no state change; the U224/U240 reproducers
  are included.
- **U233/U30.** Each callback now adds one `bql_locked()` call and a
  thread-local increment/decrement; U30's D4 callback-cost baseline
  should include that.
- **Still open/untouched at U29:** U225 (`accepts` deferred); new
  low follow-ups: the main-thread assumption above, the guard covering
  `pyqemu.board` only (raw low-level extension and `SpawnedMachine`
  unguarded), and the pre-existing stale `_qemu.pyx` module docstring
  (`pyqemu/qemu/_qemu.pyx:77-81`) / `_Construction` P2 comment
  (`pyqemu/qemu/_qemu.pyx:2487-2490`) about the GIL. U230 (IRQ path)
  was later resolved by the user's 2026-12-18 option B decision (no
  Python peripheral `irq_out` or IRQ path in v0).

### U30 implementation notes (2026-12-18)

`qemu:U30` (commit `227275ac81`, `pyqemu: add U30 peripheral example
and callback baseline`) adds the runnable example, its fresh-child tests
and the U233 baseline; no C or extension code changed.

- **Example** (`tests/pyqemu/peripheral_example.py`). A `Counter`
  `Peripheral` with one 0x10-byte region of 32-bit registers
  (`:43-91`): `COUNT` at 0x0 and `STEP` at 0x4 (read/write), `TICK` at
  0x8 (read returns `COUNT`; write adds `STEP` modulo 2**32), any other
  offset a `PeripheralDecodeError` (`:38-40,74-91`). It runs in a
  `Machine.local` hook (`:113-133`) with `realize`/`reset`/`unrealize`
  events, destroys a `temp0` instance inside the hook and creates a
  replacement on the same name and address (`:121-130`), writes and
  masks `COUNT`, resets the machine (`:160`), and closes through the
  context manager (`:133,172`). It uses no `irq_out`: U230 is resolved
  by the user's 2026-12-18 option B decision (no Python peripheral
  `irq_out` or IRQ path in v0), and the example header (`:9-10`) records
  the resolved wording.
- **Tests** (`tests/pyqemu/test_peripheral.py`). Two new fresh-child
  scenarios bring the file to 22 scenarios:
  `test_example_peripheral` (`:1539-1628`) covers the example's
  registers, mask, decode error, `Raising` error injection/clamping,
  destroy/teardown, replacement independence, reset and close;
  `test_example_script` (`:1629-1660`) runs the example script itself
  through `run_example_script()` (`:146-160`) and checks its JSON
  state.
- **U233 baseline** (`tests/pyqemu/peripheral_bench.py`). A standalone
  measurement (not a pytest gate) comparing the vCPU-thread Python
  peripheral MMIO slope and the stock PL011 MMIO slope (`vcpu-python`
  vs `vcpu-c`) against the same reads from the main thread with the GIL
  already held (`main-python` vs `main-c`); two access counts give
  slopes, and the vCPU extra minus the main-thread extra estimates the
  per-callback `PyThreadState` creation/destruction cost
  (`:1-40,230-301`). The estimate includes the `noexcept with gil`
  `PyThreadState` setup/teardown and U29's `bql_locked()`/thread-local
  callback-depth work in the combined vCPU boundary; they are not
  isolated separately.
- **U233 baseline command and result** (main session):
  `LD_PRELOAD=/usr/lib/gcc/x86_64-linux-gnu/15/libasan.so ASAN_OPTIONS=detect_leaks=0:abort_on_error=1 UBSAN_OPTIONS=halt_on_error=1:print_stacktrace=1 PYQEMU_PKGDIR=/media/2TB/mouse/qemu/qemu-wt-u30-build/pyqemu /media/2TB/mouse/qemu/qemu-wt-u30-build/pyvenv/bin/python3 tests/pyqemu/peripheral_bench.py --repeat 3`
  on arm-softmmu (debug, ASan/UBSan, counts `2000,12000`, repeat 3).
  Median ns/callback: `vcpu_python` 90324.3224, `vcpu_c` 59882.9537,
  `vcpu_python_extra` 30441.3687, `main_python` 5416.2835, `main_c`
  2061.3687, `main_python_extra` 3399.1434, `pythreadstate_estimate`
  27042.2253. This is a debug ASan/UBSan baseline, not
  release-representative; separate child processes and host noise make
  individual repeats vary (roughly 25-29 us for the estimate across the
  three repeats).
- **U30 verification gates** (main session):
  `scripts/checkpatch.pl` 0 errors / 1 added-file `MAINTAINERS` prompt
  (`tests/pyqemu` has no `MAINTAINERS` entry); `ninja -C
  /media/2TB/mouse/qemu/qemu-wt-u30-build pyqemu-arm-softmmu
  qemu-system-arm` rc=0; ASan/UBSan pytest
  `tests/pyqemu/test_peripheral.py` 22 passed; build-tree
  `./run meson test --suite pyqemu` 10 OK / 0 fail / 1 skip
  (`pyqemu-link`, exit 77, no protobuf runtime).
- **Known low review notes (unverified/limitations, follow-up tracked
  separately):** the benchmark's printed command omits the
  sanitizer/`PYQEMU_PKGDIR` environment (`:251-252`); the default
  `--repeat 1` is noisy and `--repeat 0` is not guarded (`:236,255,292`);
  `vcpu-c` checks only guest status, not the PL011 read value
  (`:153-154`); and the example header's bare invocation (`:18-19`) needs
  the ASan preload on sanitizer builds.
- **Still open/untouched:** U225 (`accepts` deferred); U230 (IRQ
  path) was resolved by the user's 2026-12-18 option B decision.

### U217 implementation notes (2026-12-21, D44)

`qemu:U217` implements D44 in `pyqemu/qemu/pyqemu-peripheral.c/.h`,
`pyqemu/qemu/_qemu.pyx`, `pyqemu/peripheral.py`, `pyqemu/board.py` and
`pyqemu/link/peer.py`; the public spelling, the port service and the
two-child test are in interconnect-protocol.md (U217 record).

- **IRQ outputs.** `Peripheral.IRQ_OUTPUTS` (0..`MAX_IRQ_OUTPUTS` = 64,
  checked before QEMU and again by the shim) outputs are registered by
  the shim's realize with `sysbus_init_irq()` after the regions
  (`pyqemu/qemu/pyqemu-peripheral.c:557-562`), so they are
  `Device.irq_out[n]`. `Machine.add_peripheral` gives the instance a
  new `PeripheralHandle` (`self.handle`) whose level list the binding
  shares; `handle.set_irq(n, level)` changes only that list.
- **Deferred commit.** Every trampoline but realize calls
  `_PeripheralBinding._commit()` after the Python body
  (`pyqemu/qemu/_qemu.pyx:2764-2821`): for each line whose level
  differs from the last committed one it calls
  `pyqemu_peripheral_set_irq()` with the GIL released and the BQL held;
  the shim keeps the committed level and calls `qemu_set_irq()` only on
  a change. Python itself still calls no QEMU function; the commit runs
  after `pyqemu_pp_leave()`, so a nested callback reached through
  `qemu_set_irq()` (a Python GPIO input, U300 below) takes the GIL and
  marks the thread itself; the commit records the level in flight
  before the shim call, so it is re-entrant (U300 review). A level set
  outside a callback (in `build` after `add_peripheral` returned, or
  another thread) or in `realize()`
  (no commit after realize: `build` has not connected the outputs yet)
  is committed after the device's next callback, normally the
  machine-ready reset, whose `reset()` may set it again first.
- **Event stamps.** `handle.set_level()` inside a callback reads no
  clock: it records the event, and `_commit()` reads
  `QEMU_CLOCK_VIRTUAL` itself under the BQL and stamps the recorded
  events with it (the wrapper reads QEMU, Python does not; D44's
  no-QEMU rule holds without an exception). Outside a callback it
  stamps with the link clock.
- **Binding lifetime.** The handle is the instance's from
  `add_peripheral` until the device releases the binding (the release
  calls the handle's hook, which clears `Peripheral.handle`); a second
  `add_peripheral` of an instance with a live binding is refused
  before QEMU. `Machine._linked` is pruned by `Device.close` and
  cleared at `Machine.close`, so it keeps no peripheral alive.
- **Reset.** The hold phase commits what `reset()` set (reset.rst
  allows driving outputs in hold). The committed level survives a reset
  if the model does not change it.
- **Link callbacks.** `link_event()` and the `done` completions run as
  callbacks under the BQL hand-off of the link thread
  (`_peripheral_link_event` / `_peripheral_link_call`): same guard,
  same exception barrier (a raise is counted, written to stderr as
  `<Class>.link callback() raised`), then the commit.
- **`link_event` application time (U301, `qemu:D46`).** The signature
  is `link_event(port, line, level, vtime_ns, applied_ns)`. `vtime_ns`
  is the sender's stamp (0: unclocked). `applied_ns` is this machine's
  `QEMU_CLOCK_VIRTUAL`, which the extension reads under the BQL just
  before the call; the callback itself still calls no QEMU. Events are
  applied on receipt, so `applied_ns - vtime_ns` is how late (positive)
  or early (negative, a future stamp) the event is. The link counts
  only late events (`events_late`, `max_lateness_ns`), measured against
  the same `applied_ns`. A four-argument override no longer matches:
  the call raises `TypeError`, which is recorded as a raised link
  callback, and such an event is timed at receipt (it has no
  application time). Details: interconnect-protocol.md, U301 record.
- **Not changed:** the callback rules (no QEMU, no wrapper, no
  blocking); `accepts` (U225); unrealize/close still release the binding
  exactly once (a commit after `unrealize()` still reaches the shim, a
  line left high at close stays high).
- **Tests:** `tests/pyqemu/test_peripheral.py` `test_irq_output_commit`,
  `test_irq_output_and_link_port_checks`, `test_link_hand_off`;
  `tests/pyqemu/test_link_port.py` (two spawned children).
- **GPIO inputs (U300):** the D44 follow-up is implemented; its public
  spelling is `Peripheral.GPIO_INPUTS`, `Peripheral.gpio_input(line,
  level)`, `PeripheralHandle.input_level(n)` / `.gpio_inputs` and
  `MAX_GPIO_INPUTS` (U300 notes below; interconnect-protocol.md U217
  record).

### U300 implementation notes (2026-12-22, D44)

`qemu:U300` adds GPIO inputs to the Python peripheral under D44 (the
follow-up "peripheral GPIO inputs: C device IRQ output -> Python ->
link"). No D6 wire or schema change, no new dependency, no QEMU core
change; the U26/U29 callback rules are unchanged.

- **Public spelling (chosen as the smallest shape next to U217's
  `IRQ_OUTPUTS`; recorded for review):** `Peripheral.GPIO_INPUTS = n`
  (int, default 0, at most `MAX_GPIO_INPUTS` = 64, a pyqemu limit,
  checked before QEMU by `pyqemu.peripheral._gpio_inputs()` and again by
  the shim); the inputs are the device's *unnamed* qdev inputs, so a
  driver connects to `Device.gpio_in(n)` like any C device's input
  (`IRQOut.connect` for a sysbus IRQ, the private `_connect_gpio_out`
  for a named/unnamed GPIO output). `Peripheral.gpio_input(line,
  level)` is the callback (default: nothing); `PeripheralHandle
  .input_level(n)` the level last seen and `.gpio_inputs` the count.
  There is no declarative input-to-port binding: forwarding to the link
  is `self.handle.set_level(port, line, level)` inside `gpio_input`.
  Named input lists are not offered.
- **Shim (`pyqemu/qemu/pyqemu-peripheral.c`).** `pyqemu_peripheral_bind()`
  takes `ngpio_in` and refuses inputs without the new
  `PyqemuPeripheralOps.gpio_in` entry (`:298`); realize calls
  `qdev_init_gpio_in()` after the IRQ outputs (`:564`). The handler
  `pp_gpio_in()` (`:502`) drops an edge driven without the BQL (D4),
  keeps the last level per input and calls `ops->gpio_in` only on a
  change and only while `realize_ok` (bound, realized, not retired); a
  level driven while not ready is recorded, never replayed.
  `pyqemu_peripheral_gpio_in_level()` (`:690`) is the test read-back.
- **Wrapper (`pyqemu/qemu/_qemu.pyx`).** `_pp_gpio_in_cb` (`:2928`) is a
  `with gil` trampoline like the others: BQL check, binding not
  released, `pyqemu_pp_enter()`, `_PeripheralBinding._gpio()` (`:2728`:
  sets the shared input level list, calls `gpio_input`, every exception
  recorded as `<Class>.gpio_input() raised ...`), `pyqemu_pp_leave()`,
  then `_commit()`. Because the commit stamps the events `gpio_input`
  recorded with `QEMU_CLOCK_VIRTUAL` read right after the callback,
  inside the driver's `qemu_set_irq()`, a forwarded link event carries
  the virtual time of the edge (interconnect-protocol.md section 6).
  The release drops the binding's reference to the shared list
  (`b._inputs = None`) with the other binding state; the handle's list
  keeps the last levels.
- **Threads and re-entry.** The callback runs on whatever thread drove
  the edge, with the BQL: a vCPU (guest write to a C device; `run()`
  released the GIL), the main thread inside a QEMU call that kept the
  GIL (`with gil` re-enters), or another peripheral's `_commit()`, which
  released the GIL around `pyqemu_peripheral_set_irq()` and is outside
  its depth mark, so the nested callback marks the thread itself. A
  peripheral's own output wired to its own input re-enters it from its
  own commit (tested). The commit is therefore re-entrant on the same
  binding and line (review round): a nested callback may change the
  level being committed (a self-wired req/ack, an A->B->A loop where A
  lowers its request on B's ack). `_commit()` writes `_committed[i]`
  *before* it calls the shim with the GIL released, so the nested
  commit compares against the level in flight and commits the newer one
  itself; the outer call never writes back after the shim returns (only
  a refusal, where nothing can nest, restores the old value). The shim
  records its level before `qemu_set_irq()`, so it nests the same way.
  Before this fix the outer call overwrote the nested result: Python
  said low, the shim and the line high, and the next request was not
  delivered. A model that inverts such a loop recurses without bound,
  as a C combinational loop would; bounding it is the open follow-up
  `qemu:U309`.
- **Teardown.** The input `IRQState`s are QOM children of the device;
  a connected output's strong link keeps one alive, with the device as
  its opaque. `Device.destroy` already refuses a device whose input a
  connected output or a foreign handle references (`_gpio_in_refs`),
  so the handler never runs on a finalized device; `Machine.close`
  retires every peripheral (`pyqemu_peripheral_close_all()`), after
  which an edge (e.g. one driven by the commit after the retiring
  `unrealize()`) is recorded by the shim and never reaches Python.
  finalize frees the level array; `device_finalize()` frees the lines
  after it.
- **Not done:** named input lists; a machine-IR `irq_in` on `python`
  nodes (D45 deferred it "until U300"; U300's verify does not include
  `pyqemu/construct.py` lowering: open follow-up `qemu:U310`); a bound
  on inverting self-loop recursion (`qemu:U309`); applying a received
  event's `vtime_ns` (U301) and the level resync (U302).
- **Stamp proof limit:** the tests show the stamp comes from the
  trampoline's commit (equal to the stopped virtual clock on the main
  thread, not the service clock; inside `[start, end]` and
  non-decreasing on the vCPU); that the commit runs inside the driver's
  `qemu_set_irq()`, at the edge's virtual time, is by construction
  (U217's stamping mechanism), not separately measured.
- **Tests:** `tests/pyqemu/test_peripheral.py`
  `test_gpio_input_declarations` (pure Python) and
  `test_gpio_input_from_c_device` (a PL061's outputs into a `Tap`, on
  the main thread and on the vCPU from the guest; the stamps; the
  guard inside `gpio_input`; re-entry from its own and from an
  `IrqRegs` commit; a raising callback; destroy refused while driven,
  allowed once disconnected, the disconnected output reaching nothing;
  no edge after the retirement at close),
  `test_gpio_input_nested_commit` (self-wired and A->B->A req/ack
  loops: Python level, shim level and input level agree, a second
  request is delivered; failed before the `_commit()` fix);
  `tests/pyqemu/test_link_port.py`
  `test_c_gpio_output_to_link` (two spawned children: A's guest drives
  its PL061, A's `Tap` forwards on `tap.lines`, B's `Sink` receives the
  four edges in order with non-zero non-decreasing `vtime_ns`). The
  peripherals and the `GPIO_TOGGLE` guests are in
  `tests/pyqemu/link_build.py`.

### U357 implementation notes (2026-12-24, D72)

`qemu:U357` implements D72 (DX8): a per-port `Attrs` template on the
serving side and an initiator-side C gate. No D6 wire or `link.proto`
change, no new capability, no new dependency; without `attrs=` and
without a gate nothing changes.

- **`LinkPort(..., attrs=Attrs(...))`.** Accepted only on an `mmio`
  port that serves (`in`/`inout`); checked in `LinkPort.__post_init__`
  (`pyqemu/peripheral.py`, `_check_attrs_fields`) against the
  MemTxAttrs bitfields, the same ranges `_board_attrs()` checks
  (`space` 0..3, `requester_id` 0..0xffff, `pid` 0..0xff,
  `address_type` 0..1, flags bool). `TypeError` for a non-`Attrs` or a
  field of the wrong type, `ValueError` for another port kind or
  direction, a field out of range, or `unspecified=True` (the template's
  absence is `attrs=None`). Default None: unspecified, as before.
- **Dispatch.** `_PortService` passes `port.attrs` to
  `_peripheral_link_dispatch(..., attrs=)`, which converts it with
  `_board_attrs()` before the hand-off; `pyqemu_peripheral_dispatch()`
  gained a `const PyqemuMemAttrs *attrs` (NULL: unspecified) and calls
  `memory_region_dispatch_read/write()` with it, so `read`/`write` see
  the template's `Attrs`. The conversion `PyqemuMemAttrs` ->
  `MemTxAttrs` is the shared `pyqemu_mem_attrs()` inline in
  `pyqemu-peripheral.h` (pyqemu-board.c's private copy removed). The
  test helper `_peripheral_dispatch` takes `attrs=` too.
- **Rule (D72).** The port's template is the ceiling of what a served
  request may claim. A future wire attribute (capability
  `'mem.attrs'/1`, deferred until a consumer exists) may only narrow it;
  the coordinator clamps. Not implemented.
- **Initiator gate: `pyqemu-attrs-gate`.** A generic sysbus device in
  the shared core (`pyqemu/qemu/pyqemu-attrs-gate.c/.h`), no target or
  board names. Properties: `downstream` (strong link to a
  MemoryRegion, typically a view's root), `size`, `allow-secure`,
  `allow-nonsecure` (both default true), `raz-wi` (default false:
  blocked is `MEMTX_ERROR`). Unnamed GPIO inputs 0 (deny-secure) and 1
  (deny-nonsecure) deny that world in both directions. Named one-line
  inputs `deny-secure-read`, `deny-secure-write`,
  `deny-nonsecure-read` and `deny-nonsecure-write` (`gpio_in(0, name)`)
  deny that world in that direction only (U376). All levels are or-ed
  and migrated. **Reset policy (user decision 2026-12-24):** the reset
  hold phase clears all six levels (`tz_ppc_reset` precedent), and the
  controller must re-drive a line after a reset. **Migration:** `deny[]`
  is always sent; the direction levels go in subsection
  `pyqemu-attrs-gate/direction` only while one is high; `pre_load`
  clears them, so a stream without it (including a first-version one)
  loads them low even where the destination reset raised them. A stream
  carrying the subsection (a level high) fails to load into a
  first-version destination. **ETZPC mapping:** `deny-secure` to unnamed
  0, `deny-nonsecure-read` and `deny-nonsecure-write` to the same-named
  inputs, so DECPROT `0b01` passes NS reads and refuses NS writes.
  Read-only QOM
  counters `blocked` and `forwarded` are for tests/inspection only:
  neither reset nor migrated. An allowed access is forwarded with the
  same attrs through an AddressSpace over the downstream
  (`address_space_ld*/st*_le`); a blocked one never reaches it.
  `MEMTXATTRS_UNSPECIFIED` has `secure` clear, so it is non-secure.
  Placement: map the link-window peripheral only into a view
  (`Machine.add_view(..., base=None)`, `add_peripheral(container=)`)
  and the gate's mmio 0 where the initiator sees the window.
- **RAM port: `pyqemu-attrs-iommu` (U395).** The IOMMU form of the
  gate for a memory (`pyqemu/qemu/pyqemu-attrs-iommu.c/.h`, shared
  core): properties `downstream` and `size` (a non-zero multiple of
  4 KiB; no `allow-*`, no `raz-wi`), the gate's six inputs, reset
  clearing and ETZPC mapping, the same world rule (`attrs.secure` only:
  unspecified is non-secure).  Its mmio 0 is an IOMMU region (4 KiB
  granule, index 0 secure / 1 non-secure): a world allowed both
  directions is translated to the downstream itself (TCG fast path,
  code execution, `address_space_write_rom()` loaders, DMA mapping);
  otherwise to a filter region that refuses (`MEMTX_ERROR`) or
  forwards each access by direction, since the TCG IOTLB translates
  without a direction.  Every level change, the reset hold and a
  migration load unmap both indices.  Reset window: the hold phase
  clears the levels and the controller re-drives in its exit phase, so
  `rom_reset()` blobs (registered after the sysbus tree) reach the RAM
  at every reset; `-device loader,data=` (registered before it) sees
  the levels of before the reset.  All six levels always migrate
  (no subsection).  `blocked`/`forwarded` count only filter-region
  accesses.  Use it in front of RAM; keep the gate for MMIO.
- **Tests:** `tests/pyqemu/test_link_port.py` `test_link_port_attrs`
  (validation), `test_port_attrs_and_gate_local` (served attrs from a
  thread without the BQL; gate S/NS, RAZ/WI, deny inputs, deny cleared
  by a system reset while the driver holds its line, re-drive, destroy),
  `test_gate_refused`, `test_served_attrs_through_gate` (two children:
  B's served write carries `secure`+`requester_id`, A's Secure guest
  goes through the gate, A's monitor read is blocked).
  `tests/pyqemu/test_tz_gates.py` `test_gate_directions` and
  `test_gate_migration` (QMP file migration; the no-subsection case
  fails without `pre_load`).

### U358 implementation notes (2026-12-24, D71)

`qemu:U358` adds the synchronous blocking proxy of D71 to the generic
shim; the default for state shared over the link stays event-mirrored
(U217/U300 ports). Spelling: `LinkPort(name, 'mmio', 'out',
region=<region>, sync=True, deadline_ms=None)`; the region becomes a
`sync_proxy` region (`PyqemuRegionSpec.sync_proxy`, a 10th spec field
in `_peripheral_bind`, 9 still accepted) whose accesses never reach
`read`/`write`.

- **C slot** (`pyqemu-peripheral.c`, `pp_sync_access`): one per device,
  `QemuMutex` + `QemuCond` from `instance_init` to `finalize`. The
  accessor (BQL held) asks `ops->may_block` (new, optional;
  `_pp_may_block_cb` is `nogil` and returns false inside a callback or
  on a thread holding the GIL), refuses in a coroutine/iothread, then
  `bql_unlock()`, waits for the slot, posts, waits for `sync_done` or a
  close, frees the slot, `bql_lock()`. The proxy region's re-entrancy
  guard is disabled (the per-device guard would stay engaged while the
  BQL is released and refuse the device's other regions); the slot
  serializes instead.
- **Server API** (`_qemu.pyx`): `_peripheral_sync_open` (BQL),
  `_peripheral_sync_close` (any thread), `_peripheral_sync_take`
  (no BQL, GIL released while waiting; None once closed),
  `_peripheral_sync_complete` (False when stale), `_peripheral_sync_stats`.
- **Lifetime.** Retirement (`pp_retire`, `pp_unrealize`, finalize)
  closes the slot for good before releasing the binding. A waiting
  accessor that came through the flat view (`address_space_*`, TCG
  `cpu_exec`) is protected by RCU and the flat view's reference; a
  direct `memory_region_dispatch_*` caller with only the BQL must hold
  its own device reference. `finalize` asserts no waiter. The child's
  sync thread holds its own `object_ref`.
- **Lock order** unchanged plus a leaf: BQL, GIL, slot mutex. The
  machine's thread holding the GIL is refused, never deadlocked: use the
  monitor or the guest for proxy accesses.
- **Epochs and stale completions (review round).** `_peripheral_sync_open`
  returns the server epoch; `_peripheral_sync_take(dev, epoch)` ends when
  the slot is closed or reopened; `_peripheral_sync_complete` is refused
  after a close even if the woken accessor has not freed the slot yet,
  so a closed access always fails with MEMTX_ERROR.
- **Caveats.** No C-side timeout (link deadline: `deadline_ms` <=
  `MAX_SYNC_DEADLINE_MS` = 60000, default 5000); RCU grace periods wait
  up to it; the BQL is released mid-access, so a main-loop timer, BH or
  DMA path reaching a proxy region loses BQL continuity (and the main
  loop blocks: mpqemu precedent). The lifetime argument (RCU plus the
  flat view's reference) holds for `address_space_*`/TCG accessors; a
  BQL-only `memory_region_dispatch_*` caller holds its own reference.
  Retirement while an access waits is untested (shared wake path).
- Tests: `tests/pyqemu/test_link_sync.py` (`pyqemu-link-sync-*`,
  `pyqemu-link-doorbell-*`).

### U373 implementation notes (2026-12-25, D5)

`qemu:U373` (`3a13c1ea19`) adds virtual time to the Python peripheral
API for the STM32MP1 models (the peripherals themselves are recorded in
`stm32mp1-bringup.md` 6.2).

- **`PeripheralHandle.vtime_ns`.** The extension reads
  `QEMU_CLOCK_VIRTUAL` in ns under the BQL it already holds just before
  every callback (`read`, `write`, `reset`, `gpio_input`, `link_event`,
  the link `done` callbacks, and later `timer_expired`/`clock_changed`)
  and stores it in a per-handle list; `handle.vtime_ns` is a pure-Python
  read (0 before the first callback, the last callback's value outside
  one).  It does not advance while the VM is stopped and is not reset by
  a machine reset.  `pyqemu_peripheral_bind()` / `_peripheral_bind` gained
  the keyword `vclock=` for that list; existing callers are unchanged,
  and the binding drops its reference to the list at release.  Under
  icount and lockstep the value is the instruction-count time, so a
  model that keeps time follows the emulated timeline deterministically
  (D5) without calling QEMU (D44).

### U386 implementation notes (2026-12-25, D44 amendment)

`qemu:U386` (`158ce870b8`) adds the virtual-clock timer facility; D44
is amended, not broken: Python still calls no QEMU function.

- **One one-shot timer per peripheral.** The C shim embeds a
  `QEMUTimer` on `QEMU_CLOCK_VIRTUAL` in the device, initialized by
  realize and armed only through the wrapper's commit.  `PeripheralHandle`
  exposes `timer_mod_ns(deadline_ns)` (absolute virtual ns, int in
  `0..2**63-1`; past deadlines expire at once), `timer_cancel()` and
  `timer_deadline_ns` (last request, `None` when not armed).  They only
  update the shared `[pending, deadline]` list: the extension commits it
  under the BQL when the current callback returns (a request made outside
  a callback commits after the next callback of the device), like IRQ
  levels.
- **Expiry boundary.** `pp_timer_cb()` runs under the BQL, takes the GIL
  in the trampoline, guards against re-entry, sets `vtime_ns` and calls
  `Peripheral.timer_expired()`; the IRQ levels, a re-armed timer and
  clock changes it makes are committed when it returns.  It never runs
  nested, never while the VM is stopped (virtual time stands still),
  never before realize or after retirement; a raise is recorded and
  logged.  The timer is cancelled before `reset()` at every reset (the
  U392 exception below), and at retire, unrealize and finalize; a
  peripheral that never arms it is unchanged.  A model that keeps
  running over a reset (a backup-domain RTC) re-arms in `reset()`.
- **STM32MP1 RTC use (`pyqemu/machines/stm32mp1_peripherals.py`).** The
  RTC computes the next alarm match analytically (no stepping) and the
  next wakeup period end, sets `ALRAF`/`ALRBF`/`WUTF` and routes the
  outputs per `SMCR` (SPIs 198/199), with `INIT` pausing alarm/ck_spre
  events and an injected test clock exposing `next_event_ns` instead of
  arming the timer.
- **Follow-ups.** `qemu:U390` tracks the timer-facility low review
  items (arm in `realize()` dropped by machine-ready reset was solved by
  U392; cancel/move before commit, dropped-fire deadline handling,
  `WUCKSEL` write-lock while `WUTE`, LSan disabled in the pyqemu test
  environment, docs).  Reset-time IRQ re-drive is `qemu:U388`.

### U392 implementation notes (2026-12-25, W54)

`qemu:U392` (`44f73a364a`) keeps a timer request made before the
machine-ready reset.

- `PyqemuPeripheralOps.reset()` gained a `bool keep_timer` argument and
  the device a per-instance `timer_ready_reset` flag.  The first reset
  of a device at or after `PHASE_MACHINE_READY` (the
  `qdev_machine_creation_done()` system reset, the only first post-ready
  reset of a pyqemu peripheral) skips cancelling the C timer, and
  `_reset()` keeps the pending `[pending, deadline]` list.  A request
  from `realize()` or a `build` callback therefore reaches `reset()`
  through `handle.timer_deadline_ns`, which may cancel or move it; the
  commit after `reset()` arms or cancels the timer.
- A `Device.reset` inside `build` (before that reset) and every later
  reset cancel as before; retire, unrealize and finalize are unchanged.
  Tests cover early-arm survival, cancel/move, pre-reset and later
  resets under default and icount clocks.  Low follow-ups (comment
  wording on the phase-based exemption, the machine_init_done notifier
  edge case, FAR deadline under icount sleep=off, test file mode) are
  tracked under `qemu:U390`.

### U393 implementation notes (2026-12-25, D44/D5)

`qemu:U393` (`90541e25be`) adds qdev clock ports to Python peripherals;
the clocks are QEMU's qdev clock tree, not link ports, and no link wire
changes.

- **Declaration.** `Peripheral.CLOCK_INPUTS`/`CLOCK_OUTPUTS` are tuples
  of names (at most `MAX_CLOCKS` = 32 each, unique among clocks and
  region names).  `Machine.add_peripheral(clocks=)` takes a mapping from
  input name to a `Clock` (a machine clock or another device's
  `clock_out`) and connects each via `Device.clock_in(name).connect()`
  before realize; an input left out stays stopped (0 Hz), and an output
  is `Device.clock_out(name)`.  The IR schema accepts `clock_in` and
  `clock_out` on `python` nodes, checks the names against the class's
  declarations at `prepare`/build, and lowers `clock_in` through
  `add_peripheral(clocks=)`; a `ClockRef(device=...)` may name a Python
  device's output.
- **Handle API.** `handle.set_clock(name, hz)` requests an output
  frequency (int in `0..2**32-1`; 0 = stopped) and only changes the
  pure-Python output list; the extension commits it with the GIL
  released and the BQL held after the current (or next) callback, calls
  `clock_update_hz()` and QEMU propagates to connected inputs.  An
  output starts stopped; a request in `realize()` is committed after the
  machine-ready reset.  `handle.clock_hz(name)` returns an input's
  current frequency (refreshed before `realize()` and every `reset()`)
  or an output's last request.  On an input change the extension records
  the new value and calls `clock_changed(name, hz)` as a callback (BQL
  and GIL held, `vtime_ns` set, what it sets committed when it returns),
  inside the propagation of the source's change.  Values are whole Hz:
  a whole-Hz rate round-trips exactly, a fractional rate is truncated by
  its producer.  Clocks are not reset by a device reset (QEMU's rule);
  a model sets output reset values in `reset()`.
- **STM32MP1 use.** The RCC `RCC_BDCR`/`RCC_RTCDIVR` model drives
  `rtc_ck` into the RTC's `rtc_ck` input; the RTC consumes the
  frequency dynamically instead of reading RCC state
  (`stm32mp1-bringup.md` 6.2).  Tests:
  `tests/pyqemu/test_peripheral_clock.py` (handle API, declarations,
  built src/sink/machine clock) and the DK2/RTC scenarios
  `test_rcc_rtc_clock`, `test_rtc_clock_input` and
  `test_rtc_rcc_events_icount`.
- **Follow-ups.** `qemu:U394` tracks the low review items (VSWRST write
  dropping other BDCR bits, clock range above ~2 GHz doc, tuple/list
  check, `WUTWF` gated, `rtc_hz` bit constants, `_realize` vtime,
  RCC_RDLSICR/RTCDIVR reset and LSI confirmation, VSWRST backup
  registers, DBP/TZCR/LSECSSD, W5 handoff RCC programming, MAINTAINERS).

### U388 implementation notes (2026-12-28, W57)

- **Reset re-drive.** `pyqemu-peripheral` has a reset exit phase
  (`pp_reset_exit`) that calls `qemu_set_irq()` on every IRQ output at
  its committed level, changed or not, while the device is ready.  The
  hold-phase commit still sends only changed levels; the exit phase
  runs after every hold phase of the reset group, so a receiver that
  cleared its input levels in its own reset (the GIC's `irq_state`,
  `pyqemu-attrs-gate` deny lines) sees a level held across the reset.
  Same shape as the ETZPC's U361 exit re-drive.  Python receivers
  filter the repeat (`gpio_level`), so no extra `gpio_input()` call.
- **Models.** `Rtc.reset()` and `Tamp.reset()` now drive the retained
  flag levels (`_drive()`) instead of lowering their outputs until the
  next access.
- **Changed expectations.** `test_link_port` and `test_tz_gates`
  (`test_gate_directions`): a Python driver holding a deny line high
  denies again right after a system reset (it used to need a re-drive).
- **Test.** `test_reset_irq_redrive` in `test_stm32mp1_peripherals.py`:
  one A15 plus `a15mpcore_priv`, RTC alarm/wakeup and TAMP tamper
  pending, `m.reset()`, the three SPIs are pending in `GICD_ISPENDR1`
  with no RTC/TAMP access.  It fails without the exit phase.
- **protobuf.** The HSEM two-child test (`pyqemu-stm32mp1-hsem-sync-*`)
  still skips (77) without the runtime.  The skip reason now names
  `meson compile pyvenv_pyqemu_group` (D33, existing opt-in).
- The RTC alarm scan is already analytic (U386 `alarm_next`, one
  calendar jump); nothing left to change.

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
- `vm_stop()` must run with the GIL released: restoring the GIL first
  deadlocks against a vCPU holding the BQL and waiting for the GIL
  (`pyqemu/qemu/_qemu.pyx:1491-1492`, `system/cpus.c:600-601`; U224).
- `valid.accepts` can be called without the BQL
  (`system/physmem.c:3681-3712`); never enter Python there unless
  guarded by `bql_locked()`.
- Finalize can run on the RCU thread without the GIL (`util/rcu.c:309`);
  never call Python without the GIL, and make the release path a no-op
  after cleanup/interpreter finalization.
- `qemu_cleanup()` does not unrealize or finalize devices
  (`system/runstate.c:1138-1183`); `_Construction.close()` therefore
  retires every peripheral (`pyqemu_peripheral_close_all()`, U28) before
  it, while Python can still be called.
- The machine-ready reset calls every peripheral's `reset(COLD)` after
  `build` returns: state set in `build` that `reset()` does not restore
  to it is lost before the machine runs.
- A timer armed or requested in `realize()`/`build()` survives only the
  first reset at or after `PHASE_MACHINE_READY` (U392); a `Device.reset`
  inside `build` and every later reset cancel it.  `timer_expired` must
  re-arm if the event repeats; a timer requested inside a callback is
  committed only after the callback returns, and `timer_deadline_ns` is
  the request (committed or not).
- `handle.vtime_ns` is 0 before the first callback, is the last
  callback's value outside one, and does not advance while the VM is
  stopped; it is not reset by a machine reset (U373).
- Clock ports are qdev clocks (whole Hz, set by the wrapper commit after
  the callback, propagated through QEMU); they are not link ports and are
  not reset by a device reset, so set output reset values in `reset()`.
  A fractional rate is truncated by its producer (U393).
- `_peripheral_bind` callers pass the per-handle `vclock=` list (U373)
  and the timer/clock lists; an existing caller that omits them is
  unchanged, but a custom binding that needs `vtime_ns` must pass it.
- QEMU's re-entrancy guard is per device (`mr->dev`), not per region;
  do not set `disable_reentrancy_guard`
  (`include/system/memory.h:605-606`).
- `sysbus_init_mmio()` asserts at 32 regions (`hw/core/sysbus.c:186`);
  validate the region count in Python before C.
- A device with no `VMStateDescription` is silently skipped by
  migration; register an unmigratable vmsd (`migration/savevm.c:1324`).
- Container-mapped regions are tracked by the wrapper (`contained`,
  container resolved by path); `MMIO.map()` refuses an already-contained
  region (`memory_region_add_subregion()` asserts it,
  `system/memory.c:2523`) and alias containers
  (`pyqemu/board.py:692-795`).
- Do not use `memory_region_enable_lockless_io()` in v0: it breaks the
  BQL serialization that makes callbacks safe and introduces cross-thread
  concurrency with the GIL (`include/system/memory.h:2031-2039`).
- Do not call `error_fatal`/`error_abort`/`exit()` from Python-reachable
  code (`binding-boundary.md:223-227`).
- A link thread waits for the BQL in a port hand-off; the machine's
  thread holds the BQL outside `run()`, so joining a link thread there
  deadlocks unless the BQL is released (`_without_bql()`, U217), and a
  thread that waits for the BQL must not hold the GIL.
- Never send on the link from a peripheral callback (it holds the BQL
  and would wait for I/O): queue through `self.handle` (U217).
- `Machine._ext` itself is refused inside a callback (the U29 guard):
  test probes that need `_in_peripheral_callback()` there capture the
  extension module before the machine runs (U300).
- A Python peripheral whose output is wired back to its own GPIO input
  re-enters from its own commit; an inverting loop never settles (U300;
  bounding it is `qemu:U309`).
- A commit that can nest (U300) must record the level in flight before
  it releases the GIL for the shim call and must not write back after
  it: a nested commit of the same line would otherwise be overwritten
  (`test_gpio_input_nested_commit`).
- A PL061 with its default `pullups=0xff` drives every output high in
  its reset hold phase: a GPIO input it drives sees an edge at the
  machine-ready reset (the U300 tests use `pullups=0`).
- Do not free or replace a Python object while a guest mapping can call
  its region callbacks; unmap/disable before releasing the binding.
- Use `object_property_try_add()` (not deprecated `object_property_add()`
  with hard-coded `error_abort`) if properties are added later
  (`include/qom/object.h:1190-1230`).

## Verification

- This change is documentation and comment-only: `scripts/checkpatch.pl`
  is `skipped` (no functional code change), build/tests/sanitizers are
  `skipped` (no code or build changes). The note was checked for path
  existence, line citations and internal links against this worktree;
  `git diff --cached --check` is clean.
- The U27 MMIO bridge, the U28 lifecycle, the U29 error/GIL boundary and
  the U30 example, tests and callback-cost baseline exist
  (`pyqemu/peripheral.py`, `pyqemu/qemu/pyqemu-peripheral.c/.h`,
  `pyqemu/qemu/_qemu.pyx`, `pyqemu/board.py`,
  `tests/pyqemu/peripheral_example.py`,
  `tests/pyqemu/peripheral_bench.py`).
  `tests/pyqemu/test_peripheral.py` (22 scenarios under ASan/UBSan and
  the meson `pyqemu` suite) covers them, except the unrealize after a
  failure later in `device_set_realized()`. The U29 code commit
  `37477fedec` reported `scripts/checkpatch.pl --no-signoff` 0 errors /
  0 warnings, `ninja pyqemu-arm-softmmu qemu-system-arm` rc=0, ASan/UBSan
  pytest 20 passed, and meson `--suite pyqemu` 10 OK / 0 fail / 1 skip
  (`pyqemu-link`, no protobuf runtime). The U30 code commit `227275ac81`
  reported checkpatch 0 errors / 1 added-file `MAINTAINERS` prompt,
  ninja rc=0, ASan/UBSan pytest 22 passed and the same meson result;
  U224/U240 were reproduced by the tests' old-order/forced-synchronous
  checks as reported. The U233 baseline is a debug ASan/UBSan
  measurement, not release-representative; open items remain U225
  (U230 resolved by the user's 2026-12-18 option B decision).
- Known skipped gates: no unit/qtest/functional/TCG run; the pre-patch
  base was not built; no aarch64 run.
- U300 (staged on `qemu/u300`, arm-softmmu debug ASan/UBSan build):
  `ninja pyqemu-arm-softmmu qemu-system-arm` rc=0 without compiler
  warnings; `scripts/checkpatch.pl --no-signoff` 0 errors / 0 warnings;
  `test_peripheral.py` 28 PASS and `test_link_port.py` 6 PASS with
  libasan preloaded (review round); meson `--suite pyqemu` 25 OK / 0
  fail. With `pyqemu/` reverted to the base (tests kept) the three
  first new tests failed (no `_gpio_inputs`, no `MAX_GPIO_INPUTS`,
  "pyqemu-peripheral has no input GPIO (unnamed)[0]");
  `test_gpio_input_nested_commit` failed on the first U300 extension
  (Python low, shim high, one edge only) and passes with the
  re-entrant `_commit()`.
- W4 notes (2026-12-25, U373/U386/U392/U393) are documentation only:
  no source change was made in this pass; the cited commits
  (`3a13c1ea19`, `158ce870b8`, `44f73a364a`, `90541e25be`) and tests
  (`tests/pyqemu/test_peripheral_timer.py`,
  `test_peripheral_clock.py`, `test_stm32mp1_peripherals.py`) were
  checked against the tree; `git diff --cached --check` was run in this
  worktree.

## References

- `.agents/decisions.md` — D1 (`:128-142`), D4 (`:144-157`), D9
  (`:224-236`), D11 (`:80-89`), D17 (`:300-316`), D18 (`:318-329`),
  D20 (`:342-353`), D21 (`:355-363`), D23 (`:375-391`), D26/D27
  (`:432-461`)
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
  `hw/ufs/ufs-sysbus.c`, `system/memory.c`, `system/physmem.c`,
  `system/cpus.c`, `system/runstate.c`, `util/rcu.c`,
  `migration/savevm.c`, `accel/tcg/cputlb.c`
- `configs/targets/riscv64-linux-user.mak`
- Store validation: `qemu:U221` (heavy validation), findings
  `qemu:U224`-`qemu:U233` folded into section 10.
- `pyqemu/qemu/_qemu.pyx`, `pyqemu/qemu/pyqemu-board.c`,
  `pyqemu/board.py`
