# High-level object model over the low-level bindings

Store: `qemu:U16` · Epic: E4 · Decisions: D8 (shape), D11 (layer
boundary), D1 (isolation), D4 (callbacks), D20/D25 (M1 hook), D17/D23
(module boundary), D26 (instantiation failure), D27 (props allowlist)
· Status: landed 2026-12-10 (design, hook and test; U16 closed); U17
implementation notes added 2026-12-10 (section 9); U19 error classes,
child fault mapping and post-cleanup guard added 2026-12-10 (sections 4
and 9); U18 Device/Bus/Clock and the U127 reference resolution added
2026-12-11 (sections 2, 4 and 9); U20 usage guide and runnable example
added 2026-12-11 (`workflows/high-level-api.md`,
`tests/pyqemu/highlevel_example.py`); U445 launcher CLI added
2026-12-29 (section 10).

## When to use

Before U17-U19 and U112 write any code, and before any change to the
D20/M1 generic machine or its construction hook. It fixes the object
model, the ownership/error/lifetime rules and the hook's phase and lock
context. Q1-Q8 were resolved 2026-12-10 (section 8); nothing here
re-opens a signed decision. For a usage walkthrough with a runnable
example and its recorded output, see
[`workflows/high-level-api.md`](../workflows/high-level-api.md).

## 1. Scope, layering, non-goals

| Layer | Owner | Holds | Rule |
|---|---|---|---|
| Generated `.pxd` (`<build>/pxd/common`, `<build>/pxd/target-<arch>`, glib tree; D30) | E2 | raw declarations | never edited, no policy (D10, D11) |
| `qemu._qemu_<target>` low level | U12/U13 (landed) | `ObjectHandle`/`ClassHandle`, thin C-named functions, BQL/phase guards, `QEMUError` | one ref per handle, checks before C (`pyqemu/qemu/_qemu.pyx:30-84`) |
| High level (this note) | U16-U19 | `Machine`, `CPU`, `Memory`, `Bus`, `Device`, `Clock`, the M1 hook | QOM visible plus Pythonic helpers (D8); lifetime and errors owned here (D11) |
| Coordinator `pyqemu` | U34 (landed) | `MachineProcess`, QMP | never imports the extension (`pyqemu/__init__.py:5-9`, `pyqemu/process.py:729-735`) |

The high level composes U13; it does not add a second ownership scheme.
Every QOM pointer a wrapper holds is an `ObjectHandle` (`_qemu.pyx:323-338`),
made by `_adopt` or `_acquire` (`:352-368`) and dropped by `object_unref`
(`:473-480`). D8: each wrapper exposes `.handle` (the `ObjectHandle`)
and `.path` (canonical QOM path), so ownership stays visible.

Non-goals: Python peripherals and Python MMIO callbacks (E6, D4/D21),
the link protocol (D6/U36), synchronization and simulated time (D5,
E10; `Clock` below is qdev's clock tree, not D5 time), the IR and
DTS/SVD importers (E5, D18), in-process multi-machine (U75), M2
(Python `MachineClass` registration, deferred by D20).

## 2. Object model

All wrapper calls hold the GIL and need the BQL on the calling thread
(the U13 guards raise `RuntimeError` otherwise, `_qemu.pyx:261-291`).

### Machine

- **Wraps** the `pyqemu-board` `MachineState` (section 5); in
  subprocess mode, a process (D1).
- **Surface:** `Machine.local(target, build, **opts)` (in-process, test
  path) and `Machine.spawn(target, build, **opts)` (child process, the
  multi-machine path). Both return a context manager with `close()`.
  Local: `.handle`, `.props`, `.cpus`, `.memory`, `.ram`, `.sysbus`,
  `.clock()`, `.attach()`, `.reset()`, `.run()`, `.rtc`, `.clusters`,
  `.gdb`, `.gdb_endpoint`. Spawned (`SpawnedMachine`): `.qmp()`,
  `.events`, `.pid`, `.peer_id`, `.rtc`, `.rtc_time()`, `.chardevs()`,
  `.gdb`, `.gdb_endpoint`, `.start_gdb()`.
- **Options** (both, checked before QEMU): `datadir`, `ram_size`,
  `props`, `rtc`, `icount`, `cpus`, `tcg_thread`, `gdb` (D91, see
  "gdb endpoint" below); `local` also `shared_memory`; `spawn` also
  `build_args`, `pythonpath`, `launch_timeout`, `shutdown_timeout`,
  `sync`, `link`, `peer_id`, `shared_memory`.
- **Construction:** `build(m)` runs only inside the hook (section 5);
  `Machine.local` validates `opts` in Python before `qemu_init` (R8).
- **Properties:** `m.props[name]` reads any machine QOM property.
  Writes (D27) are limited to the allowlist `WRITABLE_PROPS` and happen
  only before the hook (`-preconfig` phase), through
  `Machine.local(..., props={...})`; see section 9.
- **RTC (U48, D5):** both take `rtc=RTCPolicy(...)` (`pyqemu/rtc.py`,
  also `pyqemu.RTCPolicy`); the default `RTCPolicy()` is the
  emulated-timeline RTC (`-rtc base=<captured host UTC>,clock=vm`),
  captured once per policy object. `Machine.spawn` resolves the policy
  in the coordinator and the child reports the applied `-rtc` argument;
  `.rtc` returns the policy. A reset keeps the RTC on its timeline; a
  new machine with the same policy starts at `epoch + offset_s` again
  (`synchronization-design.md` section 12).
- **Reset:** `m.reset()` calls `qemu_system_reset()` when the VM is
  stopped, `qemu_system_reset_request()` when it runs
  (`docs/devel/reset.rst:330-366`). Needs `PHASE_MACHINE_READY`.
- **Teardown:** QEMU cannot destroy a machine. `close()` (and
  `reset()`/`run()`) run on the thread that built the machine, else
  `RuntimeError`. `close()` releases every
  live wrapper (reverse creation order, BQL held), then
  `qemu_cleanup()` once; the process cannot host another machine (D1,
  D23). Spawned: `close()` is `MachineProcess.stop()` semantics.
- **Owned:** one ref on the machine object; a weak registry of the
  wrappers it created. **Borrowed:** `current_machine`.
- **Errors:** second machine in a process -> `RuntimeError` (guard
  `phase_check(PHASE_MACHINE_CREATED)`, no new global); invalid option
  -> `ValueError` before C; hook failure -> `ConstructionError`.

### CPU

- **Wraps** `CPUState` (a bus-less device).
- **Construction (hook only):** `m.add_cpu(type, **props)`:
  `object_new` -> properties -> `object_property_add_child(machine,
  "cpu[n]")` -> `qdev_realize(cpu, NULL, &err)` ->
  `qemu_register_resettable(cpu)`. Not `cpu_create()`, which exits on
  error (`hw/core/cpu-common.c:60-69`); the resettable registration is
  needed because CPUs are not on the qbus tree (`reset.rst:360-366`).
- **Surface:** `m.cpus` (`qemu_get_cpu(i)`, `_acquire`d), `.index`,
  `.pc` (`cc->get_pc`, `include/hw/core/cpu.h:173`), `.pc = v`
  (`set_pc`, VM stopped only), `.reset()` (`cpu_reset`). Since U416
  (D69), `.register(n)` reads a CPU register by gdb-stub register
  number (for example Arm AArch32 r0..r15 = 0..15 and CPSR = 25), and
  `.set_reset_registers(registers, pc=None)` is a construction-hook-only
  call that stores per-machine reset values re-applied after each CPU
  reset; bad types, register numbers or values raise
  `TypeError`/`ValueError`, an unknown or unwritable register raises
  `QEMUError`. Other register access is not v0 (target headers, F5).
- **Teardown:** machine lifetime; no unrealize (vCPU threads). `close()`
  drops the handle ref only. **Owned:** handle ref; the QOM tree owns
  the creation ref after parenting.
- **Errors:** unknown type `KeyError`, not a CPU `TypeError`, PC write
  while running `RuntimeError`. A realize failure is a hard construction
  failure (D26, section 9): `RealizeError` at the call, the
  construction poisoned, `ConstructionError` from
  `Machine.local`; the CPU is unparented but not unreferenced.
- **Clusters (D91 GD6, U490):** `m.add_cluster(cluster_id=None) ->
  Cluster` (hook only) makes an unrealized `cpu-cluster` at
  `/machine/cluster[<id>]`; id in `[0, MAX_CLUSTERS)` = `[0, 255)`,
  unique, default the lowest free. `m.add_cpu(type, cluster=c, **props)`
  parents the CPU as `<cluster>/cpu[k]` through
  `_Construction._add_child(name, dev, parent=)` and does **not**
  realize it. `c.realize()` (or the end of `build`, `Machine._hook`
  after `build(m)` returns) realizes the cluster, which writes its id
  into every CPU below it, then the CPUs in add order (their
  `cpu_index`). The order is QEMU's (`hw/arm/xlnx-zynqmp.c`): TCG copies
  `cluster_index` into the CPU's cflags when the vCPU thread starts at
  CPU realize (`accel/tcg/tcg-accel-ops.c:66`), so a CPU realized before
  its cluster stays unassigned. Refused before QEMU: a bad/duplicate id,
  an empty cluster (`ValueError`; QEMU asserts), adding to a realized
  cluster, a second `realize`. A clustered CPU counts towards the smp
  limit when added. Work that needs a realized CPU
  (`set_reset_registers`, `.index`, GPIO lines, a GIC realize that
  looks CPUs up) comes after `c.realize()`. `CPU.cluster_index` reads
  `CPUState.cluster_index` (`pyqemu_board_cpu_cluster_index()`; None for
  a loose CPU). Loose CPUs are unchanged (QEMU's implicit cluster; they
  must be identical). Each cluster is a gdb inferior (pid = id + 1).

### gdb endpoint (D91, U490)

- **Option:** `gdb=` on `Machine.local`/`Machine.spawn`, off by default:
  `True` (TCP `127.0.0.1`, port 0), `'tcp:HOST:PORT'`, `'unix:PATH'`,
  `'chardev:NAME'` (a `socket` chardev of the build), or
  `GdbEndpoint(tcp=(h, p) | unix=path | unix=True | chardev=name,
  wait=False, allow_remote=False)`. Refused before QEMU: `stdio`,
  `tcp::PORT`, `none`, a comma option tail, a bare port, a non-loopback
  host without `allow_remote`, a Unix path whose directory is not this
  user's mode-0700 directory or that exists as a non-socket.
- **Launcher default (GD1):** `pyqemu --gdb tcp|unix [--gdb-wait]` sets
  `PYQEMU_GDB`/`PYQEMU_GDB_WAIT`; `pyqemu.board.gdb_default()` turns
  them into a per-machine endpoint (port 0, or `unix=True`: a fresh
  socket in a new 0700 `mkdtemp` directory under `PYQEMU_STATE_DIR`,
  removed when the machine closes / the child is reaped). An explicit
  `gdb=` (including `False`) wins; a spawned child is always given the
  coordinator's resolved endpoint, never the default again.
- **Start:** not `-gdb` on the argv: QEMU's `-gdb` start is
  `foreach_device_config_or_exit()` (`system/vl.c`), which exits the
  process on a port in use. `Machine._start_gdb()` calls
  `pyqemu_board_gdb_start()` → `gdbserver_start()` once the construction
  finished (machine-ready, VM not running: where `-gdb` starts it),
  with a QEMUError (local) / `LaunchError` (spawn, phase `setup`) on
  failure. A `chardev:` device is checked first (exists, socket, no
  frontend: `gdbserver_start` attaches with `&error_abort`). While a
  `tcp`/`unix` endpoint is set, `add_chardev('gdb')` is refused (the
  stub's chardev id). GD5 also binds a `chardev:` endpoint: its
  `add_chardev` is refused (before QEMU) on a non-loopback host or a
  path outside the user's 0700 directory, and `_check_gdb_chardev()`
  re-checks the made chardev (QEMU's TCP description, the Unix path)
  before the stub starts; `allow_remote=True` lifts both. A pyqemu
  machine without a CPU and an endpoint is a `ValueError` ("pass
  gdb=False"): with the launcher's `--gdb` every pyqemu machine gets
  one, so a CPU-less pyqemu helper must pass `gdb=False` explicitly
  (strict, not auto-skipped; the raw-QEMU host uplink child of
  `pyqemu.link.uplink` is not a `Machine` and is unaffected by
  `PYQEMU_GDB`). `GdbEndpoint` is immutable; a Unix path with
  `,`/`=`/NUL is refused.
- **Run-time start (D91 follow-up, user-approved 2027-01-01):**
  `SpawnedMachine.start_gdb(endpoint=None)` starts the stub on a
  running child launched without `gdb=` over QMP HMP `gdbserver`, and
  returns the `GdbEndpoint` (bound TCP port or generated Unix path;
  a `chardev:NAME` endpoint keeps only the name, and `gdb` is the
  `ChardevInfo` with its address); `gdb`/`gdb_endpoint` report it
  afterwards. `endpoint` has the `gdb=` grammar and `None` is TCP
  `127.0.0.1` port 0 (never the launcher default); `False` is refused
  (`TypeError`). A child launched with `gdb=False` is the intended use
  under `--gdb`. `wait=True`, the `gdb=` grammar refusals, GD5 Unix and
  `chardev:` checks (socket server from `query-chardev`, no attached
  frontend: `frontend-open` plus a QOM walk of the device chardev
  properties `chardev`/`chardev0`..`7`/`chrA`/`chrB`/`chrdev`/
  `serialN`/`parallel`, so a closed-frontend device is refused too)
  are `ValueError`; a closed child, one launched with `gdb=`, a second
  `start_gdb()` and an HMP failure (CPU-less, port in use) are
  `MachineError` (the HMP failure carries QEMU's error text).  The
  checks are Python-side only: a direct HMP `gdbserver chardev:NAME`
  bypass still aborts QEMU on an attached frontend (accepted residual,
  follow-up qemu:U505).  `GdbEndpoint(unix=True)` makes a 0700
  directory removed on close and on an HMP failure. `Machine.local` is
  not extended.
- **Stop at start (GD3):** `wait=True` makes `run()` skip `vm_start()`
  (`_run_main_loop(start=False)`); gdb `continue` or QMP `cont` starts
  it. Lockstep attaches the virtual-clock hook as before, so the
  barrier waits for the stopped peer.
- **Reporting (GD4):** `Machine.gdb`/`SpawnedMachine.gdb` → `ChardevInfo`
  of `gdb` (or the `chardev=` one): `.tcp` with the bound port, `.unix`,
  `.connected`; the child's ready report carries it. `.gdb_endpoint` is
  the resolved `GdbEndpoint`. `SpawnedMachine.chardevs()` lists `gdb`
  and hides QEMU's generated `#...` ids (the stub's HMP chardev).
  `Machine.gdb` needs the BQL: not from a thread while `run()` runs.
- **Behaviour:** one stub per process, so one endpoint per instance;
  stops are all-stop per instance, independent across instances (GD7);
  memory reads run on the main loop with `current_cpu == NULL` and
  `attrs.debug` (a 2-CPU `arm_gic` read is guarded by qemu:U407: warns
  once and uses CPU 0). Security framing in `pyqemu-gdb.md` GD5.
  Recipe: `workflows/pyqemu-gdb.md`.

### Memory

- **Wraps** `MemoryRegion` and `address_space_memory`.
- **Surface:** `m.memory` (root container, `get_system_memory()`),
  `m.ram` (`machine->ram` from `-m`, `default_ram_id`),
  `m.add_ram(name, base, size, priority=None, container=None)` (U269:
  `priority=`/`container=` as `add_rom`), `m.memory.read(addr, n)` /
  `.write(addr, data)` (`address_space_read/write`,
  `MEMTXATTRS_UNSPECIFIED`). U256 adds `m.add_rom(name, base, size,
  priority=None, container=None)`, `m.add_container(...)` (same
  arguments) and `m.add_alias(name, base, target, offset=0, size=None,
  priority=None, container=None)`, and `Region.readonly`, `.alias_of`,
  `.alias_offset`, `.priority`, `.container`. `Region.readonly` is the
  region's own `mr->readonly`, not the effective view: an alias of a ROM
  reports its own flag (False) while guest writes through it still fail.
  U270 adds `m.memory.write_rom(addr, data)`, `Region.unmap()` and
  `Region.remove()` (below).
- **Shared RAM (U356, D60, D70):** `m.add_shared_ram(name, base, size,
  fd=, path=None, offset=0, priority=None, container=None)` is the
  `RAM_FD` kind of `pyqemu_board_add_region()`:
  `memory_region_init_ram_from_fd(..., RAM_SHARED, dup(fd), offset)`
  plus `qemu_ram_set_idstr()` only (no `vmstate_register_ram`, so the
  block is not migratable). `fd` is a `pyqemu.shared.SharedWindow`
  (its window is the permitted range: a larger region is ValueError),
  a `SharedMemory`, or an int fd the machine never owns (the RAM block
  owns a duplicate; the C side refuses a non-regular file, unaligned
  size/offset, or a range past the end of the file, which it never
  grows). `path=` raises `NotImplementedError` (shared-file wave).
  `base=None` creates the region unmapped (the C `map=false` case): a
  backing that `add_alias` windows show. The first `RAM_FD` region adds
  a machine-owned `migrate_add_blocker()` (removed by the finalize), so
  QMP `migrate` and HMP `savevm` fail with "the pyqemu-board machine has
  shared RAM (<name>) ... (D70)" (tested). QMP `snapshot-save` is a job:
  it goes through the same `save_snapshot()` check and fails
  asynchronously (job error), untested. Under `-only-migratable`,
  `migrate_add_blocker()` refuses (-EACCES), so the first
  `add_shared_ram` fails with a QEMUError "disallowing migration blocker
  (--only-migratable) for: ..." and maps nothing (the duplicate fd is
  closed). The permitted window of a `SharedWindow` is a cooperative
  limit enforced in Python, not an isolation boundary: the child
  inherits the whole memfd and C checks only alignment and EOF. The
  memfd is sealed against resizing (`F_SEAL_SHRINK|F_SEAL_GROW|
  F_SEAL_SEAL`), not writes.
  `Machine.flush_code(region, offset=0, size=None)` /
  `Region.flush_code()` (thread that built the machine, build or ready)
  and `PeripheralHandle.flush_code(region, ...)` (inside a peripheral
  callback; committed by the binding's `_commit()` after the callback,
  as IRQ levels are) call `pyqemu_board_flush_code()`:
  `tb_invalidate_phys_range(NULL, ram_addr, last)` on a `RAM_FD` region
  or an alias window of one, nothing without TCG. Rule: another
  process's writes never invalidate local translations; code in shared
  RAM runs only after an explicit flush at a release point (link
  barrier, release-from-hold). `Machine.local(shared_memory=[...])`
  and `Machine.spawn(shared_memory=[...])` set `Machine.shared_memory`
  (name -> `SharedWindow`). Tests: `pyqemu-shared-ram-<target>` and
  `pyqemu-shared-ram-linked-<target>`.
- **Construction:** a fork C helper (`pyqemu_board_add_ram`, the
  low-level seam `_board_add_ram`; the high-level `add_ram` goes
  through `pyqemu_board_add_region()` since U269) allocates
  the region, calls `memory_region_init_ram_flags_nomigrate(mr,
  OBJECT(machine), name, size, 0, &err)` and
  `vmstate_register_ram_global(mr)`, and maps it. Not
  `memory_region_init_ram()`: its migration registration does
  `DEVICE(owner)`, which asserts on a machine owner
  (`system/memory.c:3570-3582`); the global registration is what
  `machine_consume_memdev()` does for the `-m` RAM. Python validates
  overlap first (QEMU does not reject an unprioritized overlap); the
  helper rejects a duplicate RAM block name, on which
  `qemu_ram_set_idstr()` aborts.
- **ROM/alias/container (U256):** one fork helper,
  `pyqemu_board_add_region()` (`pyqemu_board_add_ram()` is its RAM
  case), creates a machine-owned region of the kind and maps it in the
  system memory or a container `Region` (`add_subregion`, or
  `_overlap` at `priority`). ROM is the RAM allocation with
  `mr->readonly` set before mapping (as `memory_region_init_rom()`,
  whose device-owner registration the machine cannot use); guest writes
  fail with `MemoryAccessError`, loaders write it with
  `address_space_write_rom()`. A container is `memory_region_init()`; an alias is
  `memory_region_init_alias()`, which takes no reference on its
  target. The target is machine-owned, `m.ram`, or owned by a device
  (U268: a sysbus MMIO region or another region the device owns, as
  `Region(m, path)`); an ownerless target (the system memory) is
  refused (`QEMUError`). When the target's owner is not the machine (a
  device, or `m.ram`'s memory backend) the helper takes `object_ref()`
  on the *holder*: the owner if `object_new()` allocated it
  (`obj->free` set), else the nearest QOM ancestor that was. Not
  `memory_region_ref(target)`: an embedded child (`object_initialize`,
  e.g. the GIC inside `a15mpcore_priv`) lives in its parent's
  allocation, and a reference on the child does not keep that memory.
  A walk that reaches the machine first takes none (machine lifetime);
  one that reaches the root without a heap object is refused.
  `(alias, owner, holder)` is recorded in a per-machine list on
  `PyqemuBoardState`; the machine's finalize drops the remaining
  references after its QOM children are finalized, and
  `pyqemu_board_alias_release()` drops one alias's reference exactly
  once (`Region.remove()` calls it after unmapping;
  `_board_alias_release()` is the test seam). A machine-owned target is never referenced (a
  self-reference cycle). This reference is separate from the owner
  reference `memory_region_add_subregion()` takes on a subregion whose
  owner differs from its container's. `Device.destroy` refuses, before
  changing anything, a device whose sysbus MMIO region is the target of
  a mapped alias (`sysbus_mmio_info()["aliased"]`,
  `mr->mapped_via_alias`) or for which a recorded alias holds a region
  of the device or of an object below it in the QOM tree
  (`_board_alias_holding()` walks the target owner's parents up to the
  machine): `RuntimeError`, "remove the alias first". The
  `mapped_via_alias` count also includes aliases that QEMU code outside
  pyqemu made, which the high-level API cannot remove; such a device is
  refused conservatively. A target that reaches the container through subregions or
  alias targets is refused (`QEMUError`): QEMU's rendering would
  recurse forever.
- **Containers (U268):** a `container=` region must live as long as
  the machine: the system memory, `m.ram` or a machine-owned region
  (`memory_region_info()["machine_lifetime"]`,
  `pyqemu_board_machine_lifetime()`). A device's region is refused:
  `memory_region_finalize()` of a container drops its subregions
  silently, so the device's destruction would unmap the machine's
  region behind the wrapper. Python refuses it with `ValueError` in
  `_check_peripheral_map` (the `add_ram`/`add_rom`/`add_container`/
  `add_alias`,
  `add_register_block` and `add_peripheral` mappings) and `MMIO.map`;
  the C backstops are `pyqemu_board_add_region()` (`QEMUError`) and
  `_mmio_map_in()` (`ValueError`). Python checks name, range, RAM/ROM
  base alignment (a multiple of pyqemu's 4 KiB `_REGION_ALIGN`, not the
  target page size; since U411 the size is any positive int: QEMU
  rounds the RAMBlock up to max(host page, `TARGET_PAGE_SIZE`) and the
  MemoryRegion keeps the exact size), window, fit, alias or
  device-region container and overlap first (`ValueError`), as
  `add_register_block` does for its mapping.
  These regions live as long as the machine unless U270's
  `Region.remove()` destroys one (below).
- **IR mapping (U269):** a `MemoryNode` lowers to the helper of its
  kind; `priority` maps to `priority=` (0 means no overlap, so `None`),
  and `container` (a `container` node id) to `container=` the `Region`
  built for that node, with `base` relative to it. `owner` must be None
  in v0: every helper-created region is machine-owned and no helper
  takes an owner (a device id is a U24 `SchemaError`). The lowering in
  `tests/pyqemu/test_memory.py` (`build_memory`) shows the mapping;
  the construction path is U24.
- **ROM loading (U270):** `m.memory.write_rom(addr, data)` mirrors
  `Memory.write` (bytes-like `data` or `TypeError`, `_check_range`,
  `MemoryAccessError` on a non-zero `MemTxResult`) over the low-level
  `address_space_write_rom()`: QEMU's loader path, which writes RAM and
  ROM (no read-only check) and silently skips bytes on a non-direct
  region (MMIO, a register block, unassigned). It always returns
  `MEMTX_OK` today.
- **Firmware loading (U442, D68, D79):** `m.load(view, path, *,
  format, address=None, offset=0, size=None, load_address_offset=0)`
  -> `LoadedImage(format, path, view, low, high, size, entry)`, with
  the shortcuts `View.load(path, ...)` and `Memory.load(path, ...)`
  (`view` is `m.memory` or a `View` of the machine; inside the
  construction hook only, on the machine's thread). It calls the C
  helper `pyqemu_board_load(ms, view_root, path, format, addr,
  file_offset, size, load_address_offset, &info, errp)` (seam
  `_board_load()`), which loads into the view's AddressSpace as QEMU's
  ROM blobs: `format='raw'` loads `size` bytes (the rest of the file by
  default) from byte `offset` of the file at `address` with
  `rom_add_blob_fixed_as()`; `format='elf'` loads the PT_LOAD segments
  with `load_elf_as()` (in a ROM transaction, so a failure adds none),
  each at p_paddr plus the signed `load_address_offset` (a
  `translate_fn`; no translation when 0). The ELF machine and byte
  order are not checked against the target (the pre-scan reads either
  byte order and refuses an unknown one). `entry` is e_entry moved virtual-to-physical
  by its executable segment as `load_elf()` does, plus the offset. The
  bytes reach memory at machine-ready and are rewritten at every system
  reset (`rom_reset()`, RAM and ROM alike); D69 direct boot keeps its
  own `_add_boot_image` path. Checks (Python first: argument
  `TypeError`/`ValueError`, then the file is opened, `OSError`, then
  the raw range against the file size, `ValueError`; the C helper
  repeats them as `QEMUError`): the view
  is the system memory or a view root, the format's arguments, the file
  range, no wrap (an ELF is pre-scanned: header, program headers with
  `e_phentsize` equal to the class's header size, as `load_elf()`
  steps by `sizeof`, segments inside the file, the zero fill dropped
  where `load_elf()` drops it (overlapping another PT_LOAD, in the ELF
  word width), `p_paddr + offset + p_memsz` inside 2^64;
  `LoadedImage.low/high` come from these ranges, not from
  `load_elf()`'s low/high, which count empty segments),
  the file bytes land on RAM/ROM of the view now
  (`address_space_translate()` with unspecified attributes, through
  IOMMU regions; an ELF's zero fill is not checked), and no overlap with
  an earlier `load` into the same view (a per-machine record on
  `PyqemuBoardState`; QEMU's machine-done ROM overlap check covers the
  rest and is returned as `QEMUError`, U117). Both overlap checks are
  per AddressSpace: views that show the same RAM (an alias, a base over
  the system memory) are not checked against each other by pyqemu or
  QEMU. Limits: QEMU's
  `rom_check_and_register_reset()` decides whether a blob is written
  once (`isrom`) by looking its address up in the *system memory*, not
  its view, so a view RAM at an address where the system memory has
  ROM is not restored by a reset; it also passes an empty system
  memory flatview to `bsearch()` (UBSan "null pointer"), so a machine
  that loads a blob maps something into the system memory. The ELF is
  read twice (pre-scan, then `load_elf_as()` by path). Test:
  `pyqemu-firmware-load-<target>`.
- **Board load targets (U446, D79):** a board constructor returns a
  `pyqemu.firmware.Board` whose `targets` share one `load(path, *,
  format, address=None, offset=0, size=None, load_address_offset=0,
  partition=None) -> Loaded`: `MemoryTarget` wraps `m.load` into a view,
  `MediaTarget` writes a raw file range to a `Drive` at a byte address
  or GPT partition; `Board.load(target, ...)`, `Board.load_all(
  [FirmwareLoad...])`, `Board.mode` (`'full'`/`'direct'`). The DK2's is
  `stm32mp157c_dk2.construct(m, ...) -> Dk2Board`
  (machine-definition-schema.md "U446").
- **Unmap/remove (U270):** `Region.unmap()` takes a region the machine
  created (`pyqemu_board_add_region()` records each one in a per-machine
  set on `PyqemuBoardState`) out of its container with
  `memory_region_del_subregion()`; it stays the machine's, its path
  resolves, and an alias keeps its holder reference. `Region.remove()`
  destroys an alias or a container: unmap if mapped, *then*
  `pyqemu_board_alias_release()`, `object_unparent()` (the region's
  only reference is the machine's child property, so it is finalized
  there) and `g_free()` (it was `g_new0()` + `memory_region_init*()`,
  `obj->free == NULL`); the wrapper closes, and other wrappers of the
  path go stale. Both run in the hook or on a ready machine, on the
  machine's thread (`RuntimeError` otherwise, as `MMIO.map`). Python
  refuses with `ValueError` an unmapped region (unmap), RAM/ROM (remove:
  `memory.rst` forbids destroying them) and the target of a mapped alias
  (`memory_region_info()["aliased"]`, `mr->mapped_via_alias`); the C
  helpers (`pyqemu_board_unmap_region()`, `_remove_region()`, seams
  `_board_unmap_region()`/`_board_remove_region()`) repeat those and
  refuse with `QEMUError` a region the machine did not create (a
  device's region, `m.ram`, the system memory), a container with
  subregions (removing it would drop them), the target of any alias in
  the QOM tree (an unmapped alias still points at it), and a region
  whose QOM reference count is not 1 (a link property would outlive the
  free). Not detectable: a region used as an `AddressSpace` root (the
  list is private to `system/memory.c`); the high-level API creates
  none. Removing an alias of a device's region makes that device's
  `Device.destroy` succeed again.
- **Lifetime:** a region lives as long as its owner
  (`docs/devel/memory.rst:138-197`); a `Region` wrapper holds a ref on
  the owner (`memory_region_ref`), never on a free-standing region.
  RAM is never unparented or deleted (`memory.rst:161-170`); only
  alias/container regions may be unparented at runtime (`Region.remove`),
  while any region the machine created may be unmapped.
- **Reset:** QEMU does not clear RAM on reset; ROM blobs reload through
  the ROM reset. The wrapper mirrors no guest state.
- **Errors:** overlap/alignment `ValueError` before C; `MemTxResult !=
  MEMTX_OK` -> `MemoryAccessError` (`.addr`, `.size`, `.result`).

### Bus

- **Wraps** `BusState`.
- **Surface:** `m.sysbus` (`sysbus_get_default`, U13), `dev.bus(name)`
  (`qdev_get_child_bus`, `_acquire`d), `bus.devices` (walk under the
  BQL, new handle per item; the Device wrappers are views, never
  attached or destroyed through them), `bus.reset()` (`bus_cold_reset`).
- **Construction:** none in v0; a bus comes from its controller's
  realize. **Teardown:** owned by its parent device; handle ref only.
- **Errors:** unknown child bus `KeyError`; wrong bus type at attach
  `TypeError` (U13 `_get_typed`, `_qemu.pyx:385-391`).

### Device

- **Wraps** `DeviceState` / `SysBusDevice`.
- **Construction (hook only):** `Device(type, **props)` = `qdev_new`
  (unrealized, handle owns the creation ref; BQL needed); a CPU subtype
  is refused with `TypeError` (`m.add_cpu` owns the D26 CPU rule).
  `m.attach(dev, bus=None, name=None)` parents it (`/machine/<name>` or
  `/machine/unattached`) and realizes it in one step; on failure it
  unparents before raising, because an unrealized device left in the
  tree aborts at machine-ready (`hw/core/qdev.c:320-337`,
  `hw/core/machine.c:1755`). A view from `Bus.devices`, a wrapper whose
  realize already failed, and a device that already has a parent are not
  attached. A `QEMUError` realize failure is D26: poison the
  construction, unparent, re-raise `RealizeError`.
- **Properties:** `dev.props[name]` get/set; set before realize only;
  name and type checked before C. `usize` is supported; array ("list")
  properties are not in v0.
- **Wiring:** `dev.mmio[n].map(addr, priority=None)`,
  `dev.irq_out[n].connect(line)`, `dev.gpio_in(n, name=None)`,
  `dev.clock_in(name).connect(clk)`, `dev.clock_out(name)`; each is a
  U18/U13 call. Mapping is allowed inside the hook or on a ready
  machine; without a priority an overlap is `ValueError`.
- **Reset:** `dev.reset()` = `device_cold_reset` (device and child
  buses), realized devices only.
- **Teardown (hook only, v0):** `dev.destroy()` before machine-ready:
  unmap the regions *this wrapper* mapped (`memory_region_del_subregion`;
  there is no `sysbus_mmio_unmap`), quiesce its input clocks,
  `qdev_unrealize`, `object_unparent`, release the handle. It refuses,
  before changing anything, a view, a device that is not a top-level
  machine child, a bus provider, a region mapped by another wrapper or
  in a container this wrapper cannot unmap, and an input line another
  output or handle still holds. Hot-unplug on a hotplug bus is not
  implemented in v0 (debt); after machine-ready `destroy()` is
  `RuntimeError`. `close()` alone drops only the Python ref; a mapped
  region keeps the owner alive (leak, not use-after-free).
- **Errors:** `UnknownPropertyError`, `RealizeError` (D26 makes it
  fatal), `KeyError`/`IndexError` for ports (U13), `ValueError` for a
  double realize, a view, or a retry after a failed realize,
  `RuntimeError` for a refused destroy.

### Clock (owner U18, Q2=A)

- **Wraps** a `TYPE_CLOCK` object (qdev clock tree).
- **Surface:** `m.clock(name, hz)` (`clock_new(machine, name)` +
  `clock_set_hz`; the machine owns it), `dev.clock_out(name)`,
  `dev.clock_in(name).connect(src)` (before realize, U13 checks),
  `clk.hz` (`clock_get_hz`), `clk.hz = v` only on a source clock
  created by `Machine.clock`, then `clock_propagate`. A device input or
  output clock refuses `hz =` even when it has no source: propagation
  does not call the clock's own callback, so the device would keep a
  stale model.
- **Teardown:** owned by its parent; handle ref only. **Errors:**
  unknown name `KeyError`; already connected/realized `ValueError`;
  setting a driven or device clock `ValueError`.

### Chardev — console transport (owner U443, D80 console option A)

- **Wraps** a QEMU chardev under `/chardevs/<name>`, created by
  `pyqemu_board_chardev_add()` (`pyqemu/qemu/pyqemu-board.c`): the QAPI
  `ChardevBackend` JSON goes through QMP `chardev-add`'s own path
  (`qmp_chardev_add()`). No pyqemu state; the only QEMU global touched
  is the existing process-wide `/chardevs` container (one machine per
  process, D1).
- **Surface:** `m.add_chardev(name, kind, *, path=None, host=None,
  port=None, append=False, logfile=None, logappend=False) -> Chardev`,
  inside the hook only. `kind`: `'file'` (needs `path`; `append`),
  `'pty'` (optional symlink `path`), `'socket'` (a server that does not
  wait for its client: Unix `path`, or TCP `host` (default
  `127.0.0.1`) and `port` (0 = any free port)). `logfile` copies guest
  output for any kind. `m.chardevs` is name -> `Chardev`. `Chardev`
  has `.name`, `.kind`, `.path` (QOM), `.host_path`, `.filename`
  (query-chardev's), `.info()`, `.pty` and `.tcp`. `ChardevInfo(name,
  filename)` parses `pty`, `unix`, `tcp` and `connected` from QEMU's
  description. A spawned machine reports its chardevs through
  `SpawnedMachine.chardevs()` (from `query-chardev`, without the child's
  own `pyqemu-qmp` and without QEMU's generated `#...` ids, such as the
  gdb stub's internal HMP chardev; a gdb endpoint's `gdb` chardev is
  listed, D91). A device's `chardev` property takes a `Chardev` (its
  id is set) or the id str; QEMU refuses a second frontend.
- **Console pattern:** build creates the chardev, then the UART with
  `chardev=chr`. The script or user attaches a terminal: `screen
  <pty>`, `socat -,raw,echo=0 UNIX-CONNECT:<path>`, or a TCP client.
  On the DK2: `build(m, console={'kind': 'pty'})` (JSON `build_args`
  for a spawn), which sets up UART4 = `stm32mp1-usart` (U450, D83).
- **Security:** the socket has no authentication or TLS. Keep TCP on
  loopback; a non-loopback `host` exposes an unauthenticated guest
  console. A Unix socket is protected only by its path permissions.
- **Teardown:** `/chardevs` owns it until `qemu_cleanup()`
  (`qemu_chr_cleanup()`: the file is closed, the pty symlink and the
  Unix socket are removed). The wrapper holds a handle ref only; there
  is no early removal.
- **Errors:** bad type `TypeError`. Malformed, empty or NUL-containing
  values, a name this machine already used, `pyqemu-qmp`, an unknown
  kind or a wrong argument mix give `ValueError`; these are checked
  before QEMU and do not poison the construction. A name QEMU already
  has from `-chardev` or QMP, an unopenable path or a port in use give
  `QEMUError` and poison the construction (D26).
- **Limits:** primitives only; a TUI, tmux or GUI layer comes later
  (D80). Socket clients, telnet, TLS and runtime addition are not
  supported (use QMP `chardev-add`). The UART I/O runs in QEMU's main
  loop, so socket and pty input reaches the guest only while the
  machine runs. The DK2 console UART (`stm32mp1-usart`, the STM32MP15
  subtype of `stm32l4x5_usart`, U450/D83) is polled with FIFOEN clear
  (TF-A, OP-TEE, U-Boot, earlycon) and has the FIFO/interrupt mode of
  Linux `st,stm32h7-uart` with FIFOEN set: 16-entry FIFOs (`fifo-depth`),
  TXFT/RXFT/TXFE/RXFF, RTOF raised as soon as RX bytes are in (no baud
  timing), reset ISR 0xC0, PRESC, and the RM0436 ID registers (UART4 is
  a UARTx: `usart=false`, HWCFGR1 0x40110110; the SVD's 0x14 is wrong).
  Register semantics: `tests/qtest/stm32-usart-test.c`. Other known
  deviations:
  no DMA, `uart_k` is fixed at 64 MHz, and the other U(S)ARTs are
  `svd_stub`. A unix path that itself ends in `,server=on`-style
  suffixes is ambiguous in `ChardevInfo.unix`.

### Netdev — network backends (owner U492, D92 Q7, N3)

- **Wraps** a QEMU netdev, created by `pyqemu_board_netdev_add()`
  (`pyqemu/qemu/pyqemu-board.c`): the QAPI `Netdev` JSON goes through
  QMP `netdev_add`'s own path (`qmp_netdev_add()`). No pyqemu state and
  no `NetClientState` pointer in Python (a netdev is its id); the net
  layer's client list is the existing process-wide one (one machine
  per process, D1).
- **Approval state:** D92 Q7 approved only `Machine.add_netdev(name,
  kind, **opts)`, the IR `NetdevSpec` and the board's `build(eth=...)`.
  The other public names below were **approved by the D92 follow-up of
  2026-12-31** (user): `Netdev`,
  `Machine.netdevs`, `Construction.netdevs`, `MachineIR.netdevs`,
  `NETDEV_KINDS`/`NETDEV_OPTIONS`/`NETDEV_REQUIRED`/`NETDEV_SLIRP`,
  `netdev_problem`, `netdev_json`, the overrides section `netdevs`,
  `soc_ir(eth_mac=, eth_netdev=)`, `eth_node`, `mac_otp`, the `ETH_*`
  constants, DK2 `ETH_MAC`, `ETH_NETDEV`, `ETH_FD_OPTIONS`,
  `eth_netdev()`, `eth_fd_options()`, `machine_ir(mac=, eth=)`, the
  `mac` key of `eth=`, the `slirp=True` keyword (of `add_netdev` and
  `eth=`) and `NetdevSpec.slirp`, and the board's `construct(eth=...)`.
- **Surface:** `m.add_netdev(name, kind, **opts) -> Netdev`, inside the
  hook only. `kind` is one of
  `pyqemu.ir.NETDEV_KINDS`: `tap`, `bridge`, `stream`, `dgram`,
  `socket`, `hubport`, `x-pyqemu-link` (a `--enable-pyqemu-link` build)
  and `user`, which needs `slirp=True` (an explicit request, D47/D93;
  `slirp` is not passed to QEMU). `opts` are the kind's QAPI members as
  QMP takes them (`NETDEV_OPTIONS`; `fd='5'`, `addr={'type': 'unix',
  'path': ...}`, `**{'poll-us': 10}`). `m.netdevs` is id -> `Netdev`;
  `Netdev` has `.name`, `.kind`, `.options` (a copy) and `.closed`. A
  NIC's `netdev` property takes a `Netdev` or the id str. IR:
  `MachineIR.netdevs` of `NetdevSpec`, lowered before the devices
  (`Construction.netdevs`).
- **Board:** `stm32mp157c_dk2.build(m, eth=...)` / `construct(m,
  eth=...)`, the analogue of `can=`: a mapping of `add_netdev` kwargs
  with `kind` and an optional board `mac` (`{'kind': 'stream', 'addr':
  {'type': 'unix', 'path': '/tmp/dk2-eth.sock'}}`, `{'kind': 'tap',
  'ifname': 'tap-dk2', 'script': 'no', 'downscript': 'no', 'mac':
  '52:54:00:d2:00:02'}`), the netdev id `eth0`. `build` (the spawn
  hook) refuses a descriptor option (`ETH_FD_OPTIONS` `fd`/`fds`/
  `vhostfd`/`vhostfds`, or an `fd` socket address) with ValueError: a
  spawned child inherits none of the caller's descriptors, and the
  number could name the child's own control socket. Pass descriptors
  through `construct` in a hook of the owning process (the socketpair
  test does). Without `eth=` the NIC has no peer: QEMU prints
  `warning: nic stm32mp1-eth.0 has no peer`, frames sent are dropped,
  and the PHY still reports the link up (no cable model). The
  alternative, a link-down NIC when unconnected, is an open choice for
  the user.
- **E3 (`x-pyqemu-link`, U494):** the netdev names a chardev the same
  hook made first: `m.add_chardev('ethlink', 'socket', path=<0700
  dir>/eth.sock)` (a server; `add_chardev` makes no client), then
  `add_netdev(..., chardev='ethlink', auth='none', **{'peer-id': ...})`;
  the coordinator's process connects to the path and
  `Coordinator.attach`es a private `SocketTransport`. The DK2's
  `build(eth=)` cannot (it makes no chardev): use `construct(eth=)` in
  a hook (`tests/pyqemu/link_eth_build.py`). A NIC peered with it
  starts link-down and comes up with the session (D94;
  `stm32mp1-ethernet.md` 11.1 and 14). A client chardev, a `secret`
  object (`auth=token`), chardev
  TLS (`auth=tls`) and `build(eth=x-pyqemu-link)` stay new-API
  follow-ups, deferred by the user (`qemu:U501`).
- **Ownership:** a descriptor named in the options (`fd`, an `fd`
  socket address) is QEMU's from the call on, as with `-netdev`; the
  caller must not use or close it, even after a failure.
- **Security:** host exposure is the backend's own
  (`docs/system/security.rst`): `tap`/`bridge` reach the host network
  the interface is on, `user` the host's sockets. QEMU stays
  unprivileged: pre-create the tap or pass an fd.
- **Teardown:** the net layer owns it until `qemu_cleanup()`
  (`net_cleanup()`); `Netdev.close` only marks the wrapper. No removal.
- **Errors:** checked before QEMU (`pyqemu.ir.netdev_problem`), not
  poisoning: `TypeError` for a non-bool `slirp` or a non-str name/kind;
  `ValueError` for a malformed or reused name, an unknown kind (`vde`,
  `passt`, `l2tpv3`, `vhost-*`, ... are not offered), `user` without
  `slirp=True`, `slirp` on another kind, an option the kind lacks, a
  missing required one, or a non-QAPI value. QEMU's refusals (a taken
  id, a type this build lacks, a QAPI type error, a backend that cannot
  open) give `QEMUError` and poison the construction (D26).

### Drive and Image — boot media and the in-house image API (owner U444, D81, D86)

- **Wraps** a block node opened by `pyqemu_board_blockdev_add()`
  (`pyqemu/qemu/pyqemu-board.c`): a QAPI `BlockdevOptions` JSON goes
  through QMP `blockdev-add`'s own path (`qmp_blockdev_add()`); the
  monitor owns the node (existing process-wide `monitor_bdrv_states`,
  one machine per process, D1). Not a QOM object and not a `_Wrapper`:
  Python names the node by its node name only, no BDS pointer crosses.
- **Surface:** `m.add_drive(name, path, *, format='qcow2',
  read_only=False, snapshot=False, tmpdir=None) -> Drive`, hook only;
  `m.drives` is name -> `Drive`. `Drive` has `.name`, `.path`,
  `.format`, `.read_only`, `.snapshot`, `.overlay`, `.size`,
  `.read(offset, size) -> bytes`, `.write(offset, data)` (flushed),
  `.allocation(offset=0, size=None) -> [(start, length, allocated)]`,
  at most 64 MiB per read/write call, offset + size within 64 bits, on
  the building thread with the BQL (in the hook
  or while not running). A device's `drive` property takes a `Drive`
  (its node name is set) or the name; qdev gives the device its own
  anonymous BlockBackend on the node. `read`/`write` use a temporary
  BlockBackend (`pyqemu_board_block_pread/pwrite`) that shares every
  permission (`sd-card` shares `BLK_PERM_ALL`), so they work beside an
  attached card.
- **Persistence (D81):** writes go to the image by default. `snapshot=
  True` is a fresh run: `pyqemu_board_image_create()`
  (`bdrv_img_create()`) makes a qcow2 overlay in `tmpdir`, the node is
  the overlay over the image (opened read-only), and the overlay file is
  unlinked right after `blockdev-add`; a persistent overlay of one's own
  is `pyqemu.media.create_overlay(m, base, overlay)` (the image API,
  hard-linked into place so nothing is clobbered). QEMU's image locking
  refuses a second node on an image a writer holds (in or out of the
  process).
- **In-house image API (D86):** C helpers in `pyqemu-board.c`
  (`pyqemu_board_image_create`, `blockdev_add`, `blockdev_del`,
  `block_length`, `block_pread`, `block_pwrite`, `block_flush`,
  `block_allocated`), Cython `_image_create`, `_blockdev_add`,
  `_blockdev_del`, `_block_length`, `_block_read`, `_block_write`,
  `_block_flush`, `_block_allocated`. Python: `m.create_image(path, *,
  format='qcow2', size=None, backing=None, backing_format='qcow2',
  cluster_size=None) -> str` (`cluster_size`: the qcow2 creation
  option, None for QEMU's default 64 KiB; `pyqemu.media` passes
  `CLUSTER_SIZE` explicitly) and `m.open_image(path, *,
  format='qcow2', read_only=False) -> Image` (node `pyqemu-image.<n>`,
  a per-machine counter; `add_drive` refuses that prefix), in the hook
  or on a ready machine that is not running. `Image` has `.name`,
  `.path`, `.format`, `.read_only`, `.size`, `.read`, `.write`
  (unflushed; only touched clusters allocated), `.flush()`,
  `.allocation(offset=0, size=None) -> [(start, length, allocated)]`
  (`bdrv_is_allocated()`), `.close()` (`blockdev-del`: flush and close;
  QEMUError, still open, if in use, e.g. an overlay's backing) and is a
  context manager; open images are marked closed at `Machine.close`
  (`qemu_cleanup()` closes the nodes). `create_image` errors are
  `QEMUError` without poison (no node, device or QEMU state left);
  an `open_image` `QEMUError` inside the hook poisons the construction
  like `add_drive` (D26), outside it does not. No external tool.
- **Teardown:** `qemu_cleanup()` closes every node (`bdrv_close_all()`,
  which flushes qcow2 metadata); a device's BlockBackend goes with the
  device. There is no early removal; `Drive.close` only marks the
  wrapper.
- **Errors:** bad type `TypeError`; malformed or >31-character name,
  a name this machine already used, unknown format, empty/NUL path,
  `snapshot` with `read_only`, `tmpdir` without `snapshot`, a
  `pyqemu-image.` name give `ValueError` before QEMU, with no poison. A
  missing/unreadable image, wrong format, a taken node name or a lock
  conflict give `QEMUError` and poison the construction (D26; the same
  for `open_image` in the hook, not for `create_image`). `read`/`write`
  past the end, a
  write to a read-only node or an I/O error give `QEMUError` (no
  poison); a closed drive gives `ValueError`.
- **Media generation** (`pyqemu.media`, D81, D86): the layout,
  GPT bytes, manifest and reuse check (`check_media`) are pure Python;
  `generate_media(m, layout, cache, *, directory=None,
  regenerate=False, local=None)` writes through the image API of a
  machine `m` in its hook (before `add_drive`) or ready: an empty qcow2
  of the layout's size, the GPT and each source written cluster by
  cluster (64 KiB, all-zero clusters skipped, so gaps and zero runs stay
  unallocated), flushed, closed and renamed into place. The manifest
  `key` is the sha256 of the layout, the member pins, the layout version
  and `GENERATOR_VERSION`; a matching key reuses the image (guest
  writes kept), a mismatch or `regenerate=True` writes it again.
  Default location `<user state>/media/<name>/`, never in the tree. The
  DK2 layout is `pyqemu.machines.stm32mp1_media.sdcard_layout`; the DK2
  wiring is `build(sdcard={'path': ...})` or `build(sdcard={'generate':
  {...}})` (`generate_sdcard` in the hook, `Machine.local` or a
  `Machine.spawn` child alike), on SDMMC1 (D84).

## 3. Ownership and lifetime rules

1. One wrapper holds exactly one `ObjectHandle`; creating calls adopt,
   lending calls `_acquire` (`_qemu.pyx:33-39`). No raw pointer is
   stored in Python except inside the handle.
2. Borrowed C pointers (a `MemoryRegion *`, `CPUState *` from the CPU
   list) live only inside one call, or behind a handle ref on their
   owner. A region handle refs its owner.
3. `close()` is explicit and idempotent; a closed wrapper raises
   `ValueError` (U13 `_get`, `_qemu.pyx:371-375`). Context managers call
   `close()`.
4. `__dealloc__` remains U13's safety net: it drops only when the BQL
   rules allow, otherwise it leaks (`_qemu.pyx:334-338`). The high level
   adds no `__del__` that touches QEMU.
5. Teardown order: unmap -> unrealize -> unparent -> unref. Never unref
   a realized device's last tree ref without unrealizing it.
6. `Machine.close()` releases its registry before `qemu_cleanup()`;
   after it every wrapper of that machine is released. A low-level
   handle still held raises `RuntimeError` on use, and is leaked, not
   unreferenced, when collected (U19 post-cleanup guard, section 9).
7. BQL: held by the in-process main thread from `qemu_init` (it is
   taken in `qemu_init_subsystems`, `system/runstate.c:1114`). Stock
   `main()` releases it right after `qemu_init` to hand it to the
   main-loop thread (`system/main.c:74`); the extension deliberately
   keeps it until `run()` makes the same handoff, so the hook and the
   P3-P6 calls run with the BQL held. The wrapper never takes the BQL.
   Lock order is BQL then GIL; `run()` releases the GIL (`with nogil`)
   around `qemu_main_loop()` so vCPU and callback threads that hold the
   BQL can take the GIL (D4).
8. Reset never frees: it restores device state; handles stay valid.
9. Per-process objects only; nothing crosses a process (D1).

## 4. Error model

| Source | Python |
|---|---|
| QEMU `Error **` | `QEMUError(RuntimeError)`, the base |
| unknown property (pre-checked, `object_property_get_type`) | `UnknownPropertyError(QEMUError, KeyError)`: `.typename`, `.name`; `str()` unquoted |
| realize failure (`qdev_realize`, `create_unimplemented_device`) | `RealizeError(QEMUError)`: `.typename`, `.path` (None when the device had no parent at the failure) |
| `MemTxResult != MEMTX_OK` (`Memory.read`/`write`) | `MemoryAccessError(QEMUError)`: `.addr`, `.size`, `.result` |
| exception in `build(m)` | `ConstructionError(QEMUError)`, `__cause__` = original |
| component instantiation failure in the hook (D26) | `RealizeError` at the call; `ConstructionError` from `Machine.local`, `__cause__` that `RealizeError`, even if build caught it |
| machine property not in the allowlist (D27) | `ValueError` before C (`TypeError` for a wrong value type) |
| `Device()` of a CPU subtype | `TypeError` before C; `Machine.add_cpu` owns the CPU rules |
| `attach`/`destroy` through a `Bus.devices` view, or `attach` after a failed realize | `ValueError` |
| `Device.destroy()` refused (not top-level, bus provider, foreign mapping/container, held input line) | `RuntimeError` before anything is changed |
| `Clock.hz` set on a device input/output clock | `ValueError` |
| missing BQL, wrong phase, closed machine | `RuntimeError` (U13 behaviour kept) |
| QOM call through a handle, or a BQL call, after `qemu_cleanup()` | `RuntimeError` (post-cleanup guard); a released handle stays `ValueError` |
| bad argument | `TypeError`/`ValueError`/`KeyError`/`IndexError` (U13) |
| spawned child fails before `build` is called | `pyqemu.LaunchError` (`MachineError`) |
| spawned child fails once `build` was called | `pyqemu.board.ConstructionError(MachineError)`: `.error_type`, `.cause`, `.exitcode`, `.output` |
| spawn timeout, malformed or missing report, QMP connect while the child remains alive through the grace | `pyqemu.LaunchError` |
| spawned child exits on its own after the ready report, before the QMP connect or while a QMP command sees the link break as it exits | `pyqemu.MachineExited` (`MachineError`): `.exitcode`, `.output` |

The subclasses keep the pre-U19 catches working: `except KeyError` and
`except QEMUError` both catch `UnknownPropertyError`, and every new
class is a `QEMUError`. Constructor shape: `(message, *attrs)`, attrs
defaulting to None, so `args == (message,)`.

**Two `ConstructionError` classes, on purpose (U19).** The extension's
`qemu._qemu_<target>.ConstructionError(QEMUError)` is raised in the
process that builds the machine (`Machine.local`, and inside a spawned
child), with the live exception as `__cause__`. The coordinator's
`pyqemu.board.ConstructionError(MachineError)` is raised by
`Machine.spawn` from the child's report, with type names (not
exceptions) and the child's exit status and output. Neither derives
from the other, and they share no base below `Exception`: a shared base
needs a module both import, which makes either the coordinator import
the extension or the extension import the `pyqemu` package (D23 keeps
the coordinator extension-free, and the low-level tests import the
extension without `pyqemu` on the path). Both public names stay;
`tests/pyqemu/test_highlevel.py::test_construction_error_classes` pins
the two MROs and that they are unrelated.

The subclasses are backward compatible with U13 tests
(`tests/pyqemu/qom_object.py:136-160`). No wrapper passes
`error_fatal`/`error_abort`; known exits are avoided by validation or a
fork helper with `Error **`: `cpu_create`, `qdev_prop_set_*`
(`error_abort`), `qdev_get_clocklist` (abort), `qemu_init` option
errors, `machine_run_board_init(..., &error_fatal)` pre-checks
(`system/vl.c:2741`), `rom_check_and_register_reset` (`machine.c:1776`).
The only C-to-Python call in E4 is the hook; its trampoline catches
`BaseException` (section 5).

## 5. Machine construction and the M1 hook (D20, D25)

**Generic type (fork-only):** `pyqemu/qemu/pyqemu-board.c` registers
`pyqemu-board-machine` (`MACHINE_TYPE_NAME("pyqemu-board")`;
`-M pyqemu-board` resolves; `TYPE_MACHINE` subclass, `null-machine`
defaults: `no_serial` etc., `default_ram_id = "ram"`, `max_cpus = 1`).
Placement: core shared objects (Q6=A), linked into every target's
extension; its state adds `hook`, `opaque`, `hook_err`, `hook_ran`.

**Proposed C API** (names illustrative):

```c
typedef bool (*PyqemuBoardHook)(MachineState *ms, void *opaque,
                                Error **errp);
bool pyqemu_board_set_hook(MachineState *ms, PyqemuBoardHook hook,
                           void *opaque, Error **errp); /* once, pre-init */
bool pyqemu_board_take_error(MachineState *ms, Error **errp);
void pyqemu_board_error(Error **errp, const char *msg); /* "%s" setg */
```

`mc->init` asserts `bql_locked()`, calls the hook once, clears
`hook`/`opaque`, stores a failure in `hook_err` and returns (Q4=F2). The
non-variadic `pyqemu_board_error` exists because pxdgen drops `...`
(`_qemu.pyx:157-160`). The hook is stored on the machine instance, not
in a global (Q3=H2).

Implemented additions: `_Construction(build, datadir, *, argv0=None,
args=(), preconfig=None)` (U17): `args` are appended to the fixed argv
(the caller builds them from validated values only: `-m`, the RTC
policy's `-rtc` (U48), the spawned child's QMP `-chardev`/`-mon` and
`-run-with exit-with-parent=on`);
`preconfig(c)` runs after `qemu_init()` and before the hook
registration, in the `-preconfig` phase with the BQL held (the
allowlisted machine properties are set there). `_poison(exc)` (U17,
D26) marks the construction failed from inside the hook whatever build
does next. `pyqemu_board_current()` returns this process's
uninitialized `pyqemu-board` after the type/phase check; the private
driver uses it after `qemu_init`. The hook's opaque is the private
`_Construction` object (it holds `build` and the parented-device set),
not `build` itself. The driver is `_Construction(build, datadir)` with
`construct()` (P2-P5) and `close()` (P8).

**Phases (in-process; the child runs the same):**

| # | Step | Phase | BQL / GIL |
|---|---|---|---|
| P0 | import extension; optional `qom_init()` | none | no / held |
| P1 | validate opts, build argv (`-M pyqemu-board -preconfig -S -nodefaults -display none -L <data>` ...) | none | no / held |
| P2 | `qemu_init(argv)` (`system/vl.c:2868`) returns at `-preconfig` (`:3888-3890`) | `LATE_BACKENDS_CREATED` (`:3826-3863`) | taken, kept / held |
| P3 | `pyqemu_board_set_hook(ms, trampoline, <PyObject*> build)`; Machine keeps the strong ref | same | held / held |
| P4 | `qemu_exit_preconfig(&err)` (`vl.c`, the body of the `x-exit-preconfig` QMP command, which returns its failure; D29): `machine_run_board_init` -> `mc->init` -> trampoline -> `build(m)` | inside hook: `LATE_BACKENDS_CREATED`; then `MACHINE_INITIALIZED` (`machine.c:1705-1706`), `MACHINE_READY`, assert-realized, sysbus reset registration, initial reset (`machine.c:1741-1786`) | held / held |
| P5 | `pyqemu_board_take_error`; on error re-raise the saved exception as `ConstructionError`; machine is poisoned | `MACHINE_READY` | held / held |
| P6 | inspect, `reset()`, memory access (VM stopped by `-S`) | ready | held / held |
| P7 | `run()`: `vm_start`, `with nogil: qemu_main_loop()` (`runstate.c:1077-1083`); returns on shutdown | running | loop-managed / released |
| P8 | `close()`: release registry, `qemu_cleanup()` once | — | held / held |

The trampoline is `cdef bool _hook(...) noexcept with gil`: the GIL is
already held, so `with gil` is re-entrant; it calls `build(Machine)`,
catches `BaseException`, saves it on the Machine, unparents any
unrealized device the session parented, and sets `*errp`. No exception
crosses C (D4, D11). The L3 wrappers pass the U13 guards inside the
hook (BQL held, `PHASE_MACHINE_CREATED` reached), which is what U112
exercises.

**In-process vs subprocess (D1):** `Machine.spawn` starts a Python
child that runs P0-P7 with the extension, receives `build` as an
importable `module:function` plus JSON arguments (no pickled closures),
exposes QMP on a socketpair like `MachineProcess`, and reports a
construction failure before exiting. QMP control is `.qmp()`; no
client object is exposed (U316 retired `.endpoint`). Since U312 the
connection behind it is pyqemu's private async `_QMPClient` on the
machine's private loop thread, shared with `MachineProcess`
(interconnect-protocol.md section 9). The D6 link runs beside QMP,
through the caller's `Link` and the child's `.peer_id`. QMP events are
`.events`, a `pyqemu.QMPEvents` (listeners, `async for`/`watch()`,
`await get()`, `wait()`/`drain()`, a bounded buffer with `dropped`),
the same type as `MachineProcess.events` (qemu:U313 option C,
implemented by U317; interconnect-protocol.md section 9).
`Machine.local` is the single-machine/test path; it inherits D23's
conditions: QEMU installs signal handlers (`vl.c:2720`) and an
`atexit` (`runstate.c:1116`), `exec_dir` is the Python binary
(`binding-boundary.md:125-130`), and the process cannot fork
afterwards.

**R8:** `qemu_init` still `exit()`s on bad options; mitigation is a
fixed, Python-validated argv and the subprocess default. **R7:** one
hook, one trampoline. **R9:** the hook wires sysbus MMIO/IRQ, which
CLI/QMP cannot. **R11:** the board and hook stay in the fork.
**Multi-instance:** no new global; one machine per process stays the
QEMU limit (`current_machine`), enforced by the phase guard.

## 6. API shape (sketches, not run)

```python
def build(m):                              # runs inside the M1 hook
    cpu = m.add_cpu("cortex-m4-arm-cpu")
    m.add_ram("sram", 0x2000_0000, 128 * 1024)
    clk = m.clock("sysclk", 168_000_000)
    tmr = Device("some-timer")             # handle owns the creation ref
    tmr.props["freq-hz"] = 1000            # before realize only
    tmr.clock_in("clk").connect(clk)
    m.attach(tmr, name="timer0")           # parent + realize, or raise
    tmr.mmio[0].map(0x4000_1000)
    tmr.irq_out[0].connect(intc.gpio_in(37))   # intc: another Device

with Machine.local("arm", build) as m:             # test path
    m.reset(); print(hex(m.cpus[0].pc))

with Machine.spawn("arm", "boards.mine:build") as p:  # D1 path
    p.qmp("query-status")
```

The high level lives in `pyqemu/board.py` (Q5=L-B). Its extension import
is lazy inside the in-process path, so `import pyqemu` and the
coordinator stay extension-free; the spawned child imports
`pyqemu.board` explicitly. The public names stay `Machine.local` and
`Machine.spawn`.

## 7. Mapping to E4 units

| Unit | Implements | Verified by |
|---|---|---|
| U16 | this note; the C `pyqemu-board` type, hook API, trampoline and private construction driver (P1-P4/P8), landed at `7aee42e9b4` | user review (2026-12-10); the meson `pyqemu` test boots `pyqemu-board` in four ASan child scenarios (no-op, raising, raise-parented, unrealized) |
| U17 | public `Machine` (local + spawn), `CPU`, `Memory`, wrapping U16's driver and owning P5-P8; D26/D27 | stored verify: create, read PC, reset, close under ASan/UBSan (`pyqemu-highlevel-<target>` in the meson suite; `tests/pyqemu/test_highlevel.py`) |
| U18 | `Device`, `Bus`, props, attach/destroy (and `Clock`, Q2); landed at `12e445a5bf` | device props, typed unknown property, device/clock lifecycle under ASan/UBSan; U127 refcount 1->2->1 |
| U19 | error classes, registry/close, post-cleanup guard | invalid property, failed realize, teardown under ASan/UBSan |
| U20 | usage guide `workflows/high-level-api.md` and `tests/pyqemu/highlevel_example.py`, index link | example output recorded 2026-12-11 |
| U112 | positive path of every U13 L3 call inside the hook | one ASan/UBSan test per stored verify |

U17 needed `include/hw/core/cpu.h`, `include/system/system.h`,
`include/system/runstate.h` and `include/system/reset.h`; the last three
are in `scripts/pxdgen-headers.txt`, `cpu.h` is a hand `extern` block
(section 9). The construction driver calls `qemu_exit_preconfig()`
(D29), declared in `include/system/system.h` and cimported from the
generated `system/system.pxd`; it is a `T` symbol of `system_vl.c.o`
and is exported by `pyqemu-core.map`. The `qmp_x_exit_preconfig`
QMP command wraps it and stays fatal on a failure after machine
creation started.

## 8. Decisions (resolved 2026-12-10)

Two more were signed during the U17 review (2026-12-10), D26 and D27;
section 9 records how U17 implements them.

All eight were taken as recommended; the options stay as the rationale.

1. **Who implements the hook — Q1=A1.** U16 landed the note and then
   the C `pyqemu-board` type, the hook API/trampoline and the private
   construction driver (P1-P4/P8); U17 wraps the driver and
   owns the public `Machine`/`CPU`/`Memory` surface and P5-P8 (S1=A).
   U16's stored verify is amended and U112 adds U16 as a blocker. A2
   (a new unit) and A3 (fold into U17) were not taken.
2. **Clock owner — Q2=A.** U18 owns Device, Bus and Clock, including
   `m.clock()`.
3. **Hook registration — Q3=H2.** Per-instance via `-preconfig` +
   `qmp_x_exit_preconfig`; no new global. `qmp_x_exit_preconfig` is a
   `T` symbol in `libqemu-arm-softmmu.a` (checked on arm only). H1 (a
   process-global slot) was not taken.
4. **Hook failure — Q4=F2.** Record the failure on the machine, finish
   creation on the partial machine, raise `ConstructionError` in Python
   and poison the process; the child exits. F1 (`error_report` +
   `exit(1)`) was not taken.
5. **Where the high level lives — Q5=L-B.** `pyqemu/board.py` is pure
   Python over U13; its extension import is lazy in the in-process
   path and the trampoline/C helpers stay in the extension. `import
   pyqemu` and the coordinator stay extension-free (S3=A). L-A
   (Cython in the per-target extension) was not taken.
6. **Generic type placement — Q6=core.** The type and hook live in the
   shared core objects linked into every per-target extension; every
   target's machine-class count moves by one and the test counts are
   updated with the hook.
7. **In-process run control — Q7=run-to-shutdown.** `run()` returns on
   shutdown; interactive control goes through QMP on a spawned machine.
8. **Error names/bases — Q8=as tabled.** Section 4 becomes public API.

## 9. U17 implementation notes

**D26 = A, instantiation failure in the hook.** A component that fails
to be instantiated inside the hook is a hard, non-recoverable
construction failure, extending Q4=F2. For a CPU, `add_cpu` catches
the `qdev_realize()` error, calls `_Construction._poison(exc)`, unparents
the CPU (so machine-ready finds no unrealized device in the tree),
invalidates its handle without unref (`_object_leak`) and re-raises the
`QEMUError`. The CPU stays on QEMU's global CPU list
(`cpu_common_realize` added it at `hw/core/cpu-common.c:241`; the list
holds no reference), so it must
not be freed: its creation reference is a deliberate machine-lifetime
leak in the poisoned process. The hook then fails with the poison as
cause even if build caught it; `Machine.local` closes the machine
(`qemu_cleanup()`) and raises `ConstructionError`; it never runs. A
spawned child reports the failure and exits 1; the coordinator stays
usable. Property errors before realize (unknown name, bad value) stay
recoverable: the CPU is unreferenced and never joined the list. Before
D26 the failed CPU stayed listed, `run()` hung and `close()` could free
it while listed.

**D27 = A, machine property allowlist.** `m.props` writes, and the
`props=` option, accept only `WRITABLE_PROPS` (`pyqemu/board.py`), with
a Python type each, checked before C (`ValueError` for a name outside
it, `TypeError` for a wrong type):

| Property | Type | Why it is safe |
|---|---|---|
| `dump-guest-core` | bool | stores a flag; a `madvise(DONTDUMP)` hint at RAM allocation |
| `mem-merge` | bool | stores a flag; a `madvise(MERGEABLE)` hint |
| `phandle-start` | int | stores the FDT phandle base; read only when an FDT is built |
| `suppress-vmdesc` | bool | stores a flag read by the migration stream |

Each setter only stores a field (`hw/core/machine.c`) and none loads a
file or exits. Excluded on purpose: `dumpdtb` (exits the process at
machine-done when the machine has no FDT; found in U17 review),
`kernel`, `initrd`, `dtb`, `firmware`, `append`, `shim`, links and every
other string property. Reads are unrestricted (bool, string and
integer types). Widening the list needs the same proof per property.

**Hand externs in `_qemu.pyx`.** The manifest gained
`include/system/system.h`, `runstate.h` and `reset.h`, which are
cimported. `hw/core/cpu.h` was hand-declared until `qemu:U118`: pxdgen
rendered the `CPUState` member `struct kvm_dirty_gfn *kvm_dirty_gfns` as
`CPUState.kvm_dirty_gfn*` (F4), which Cython rejects. Since fork
`40a52d0` the header is in the manifest (class `common`) and
`_qemu.pyx` cimports `hw.core.cpu`. `system/memory.h` was hand-declared
until `qemu:U119`: pxdgen rendered the builtin `__int128_t` behind
`Int128` as `ctypedef __int128 __int128_t`, which Cython rejects (F6).
Since fork `8d3c2fc` it is `ctypedef long long __int128_t` and
`_qemu.pyx` cimports `system.memory` (`memory.address_space_read`/
`_write` need no C-name alias). Hand-declared still: the `RunState`/`ShutdownCause`
values (the QAPI header is generated; pxdgen declares the enums opaque),
`MEMTXATTRS_UNSPECIFIED`/`MEMTX_OK`, and `PyEval_SaveThread`/
`PyEval_RestoreThread`: `run()` releases the GIL by hand around the
generated `qemu_main_loop()`, which pxdgen does not mark `nogil`, rather
than declaring the function twice.

**Memory.** A region is named by its canonical QOM path and resolved per
call; `Region` holds a handle on `mr->owner` (not
`memory_region_owner()`, which returns the QOM parent). The overlap
helper returns a bool and the name, so an unnamed overlapping region is
still an overlap.

**Spawn.** The child is `python -c "import pyqemu.board ..."` with the
build reference, JSON arguments, a QMP socketpair fd and a report pipe
fd; it reports `ready` or the error before running, and a malformed or
missing report, or a timeout, is `LaunchError` with the child killed and
reaped. A QMP connect failure after the ready report is `LaunchError`
while the child remains alive through the one-second grace, but a child
that exited on its own (a guest that shut down immediately) is reaped
and is `MachineExited`; the same grace and typed exit apply when a QMP
command's link breaks while the child is in `qemu_cleanup()`, while a
QMP failure on a child that stays alive is `MachineError`. The default
datadir is resolved in the child, next to the extension it imports.

**U19, errors and lifetime.** The classes of section 4 are defined in
`_qemu.pyx` next to `QEMUError`; `pyqemu.board` raises
`MemoryAccessError` itself (the low-level `address_space_read/write`
return the `MemTxResult`). `add_cpu`'s D26 path is unchanged: the
`RealizeError` (path `/machine/cpu[n]`, the CPU was parented first) is
poisoned, the CPU unparented and leaked, and re-raised.

*Spawn child faults.* The child's report gained `phase`: `setup` if
`build` was never called (build module/function import, options, the
default datadir, the extension import, `qemu_init()`, the `-preconfig`
properties), `build` once it was (the hook, D26, the rest of the
construction). The coordinator raises `LaunchError` for `setup` and
`ConstructionError` for `build`; an error report without a known
`phase` is malformed (`LaunchError`). The marker is a wrapper around
`build` in `_child_main`, so it is exact whatever the exception type.
Tested: an unimportable build function, and an absent target extension
with and without `datadir=` (the arm-only build's `aarch64`).

*Post-cleanup guard.* `_Construction.close()` sets the module flag
`_cleaned_up` after releasing its own references and right before
`qemu_cleanup()`. From then `_get()` (every handle access), `_check_bql()`
(every BQL call) and `_check_class()` (object creation) raise
`RuntimeError`, `construct()` refuses to start, `repr()` of a handle does
not touch QEMU, and `ObjectHandle.__dealloc__` leaks instead of calling
`object_unref()`. The flag is a process-lifetime cleanup guard, not
machine state: QEMU allows one machine and one `qemu_cleanup()` per
process (D1, D23), it is never reset, and it cannot couple two machines.
Class lookups (`object_class_by_name` and friends, `ClassHandle`) stay
usable: QOM classes live as long as the process.

**U18, Device/Bus/Clock and U127.** The public surface is section 2.
`Device(type, **props)` finds the process's one live machine through a
module weakref (`board._live`) set in `Machine._hook` once the
one-machine guard passed, so the signed `Device(type)` shape needs no
machine argument; it is cleared when the machine closes. A
`Bus.devices` wrapper is a view: `attach`/`destroy` refuse it, and a
wrapper whose `qdev_realize` failed is not attached again, so a stale
or partially realized device cannot be re-realized or destroy an
embedded child. `attach` parents a named device with
`_Construction._add_child`; a nameless one is parented by
`qdev_realize` under `/machine/unattached`. On a realize `QEMUError` it
poisons (D26), unparents and re-raises; `object_unparent` runs
`device_unparent`, which unplugs the device from its bus. The bus
reference is dropped through `call_rcu`, so while the hook holds the
BQL the count stays 1->2 and only the RCU thread brings it back to 1;
`_drain_call_rcu()` is the test-only way to wait. U127 is therefore
pending, not leaked. `destroy` checks everything before it changes
anything and refuses a non-top-level device, a bus provider, a
foreign/contained mapping and a held input line. `Clock.hz` is
writable only on a `Machine.clock` source; `usize` properties are
supported, array (`list`) ones are not.

**Debts.** `Machine.reset()` on a running VM (the
`qemu_system_reset_request()` branch) is not reachable in-process while
`run()` blocks, so it has no in-process test; the spawned path is
covered through QMP `system_reset`, QEMU's own request path, with a
reset-observable PL011 IBRD state assertion (U121). The unnamed-overlap
branch is fixed in C but has no test (no existing device or low-level
call maps an unnamed region into system memory). The meson gate covers
the local verify and D26/D27; `Machine.spawn` is manual-pytest only,
and the workflow note's "Test gate" records the command (U121). The
highlevel child's PYTHONPATH omits `<srcdir>/python` and relies on the
build venv's `.pth`. A datadir removed between the coordinator's check
and the child's is not tested (no deterministic hook); it takes the
same `setup` path as the missing default datadir. `add_cpu` calls
`_poison`/`object_unparent` before `_object_leak`; a raise in either
would let the outer unref free a listed CPU (no reachable path today).

U18 debts: `Device.destroy()` is hook-only; the hotplug-bus branch of
`docs/devel/qom.rst:448-454` is not implemented in v0. It refuses a
device whose region is in a container the device owns, a device with
incoming `link<>` references, and does not walk non-bus QOM children; a
`Bus.devices` view can still map MMIO or connect an IRQ output (the
owner's `destroy` then refuses the mapping). `_live` is a module
weakref; revisit it with U75 (in-process multi-machine). `usize` has no
arm-softmmu device that exercises it; array (`list`) properties are
unsupported. Run `ninja` before the standalone pytest: pxdgen
regenerates and relinks the extension, and a concurrent pytest sees a
short `.so`. `add_cpu` twice raises `RuntimeError` (U133,
`test_add_cpu_twice`); `_NAME` still accepts a trailing newline (`$`
rather than `\Z`, U134).

## 10. Launcher CLI (D82, U445)

`python -m pyqemu [--build DIR] [--target TARGET] <target.py> [args...]`
runs a target script with the build's environment (`pyqemu/cli.py`,
`pyqemu/__main__.py`). It creates no machine and adds no process
semantics (D1, D23, D82): the script itself uses `Machine.local` for
single-machine tests and `Machine.spawn` plus a `Coordinator` for
multi-machine or real runs. Run it under the build pyvenv from the
source tree, e.g.:

```bash
cd <source>
<build>/run python3 -m pyqemu target.py arg1
```

or `<build>/pyvenv/bin/python3 -m pyqemu ...` with the source root in
the working directory or `PYTHONPATH`. On an ASan+UBSan build the
extension needs the sanitizer runtime preloaded first, as in the
[`high-level-api` workflow](../workflows/high-level-api.md) ("Run the
example"): set `LD_PRELOAD=$(cc -print-file-name=libasan.so)`,
`ASAN_OPTIONS=detect_leaks=0:abort_on_error=1` and
`UBSAN_OPTIONS=halt_on_error=1:print_stacktrace=1` for the launcher
command (otherwise the extension load fails with "ASan runtime does not
come first in initial library list"). No install step or generated
`pyqemu` console script exists yet: the `pyqemu` console script/entry
point needs a configure/meson packaging hook (a build-tree wrapper or a
pyvenv entry point under `<build>/pyvenv/bin`), recorded as a follow-up.

Launcher options precede the script (`--build`, `--target`, `--gdb
tcp|unix`, `--gdb-wait`, `-h/--help`, `--` ends them; the gdb flags set
`PYQEMU_GDB`/`PYQEMU_GDB_WAIT`, the default gdb endpoint of D91 GD1);
everything from the target path on is passed to the script unchanged. The build tree is found from `--build`,
`PYQEMU_BUILD`, `PYQEMU_PKGDIR`'s parent, the build pyvenv
(`sys.prefix`), `MESON_BUILD_ROOT`, or the working directory and its
parents (whichever has `meson-info`). The target is `--target`,
`PYQEMU_TARGET`, or the only `qemu._qemu_<target>` extension built in
`<build>/pyqemu/qemu`; a missing, invalid or ambiguous target is an
error (exit 2). The script sees, exported for it and its spawned
children:

- `PYTHONPATH` with `<build>/pyqemu` and the source tree prepended;
- `PYQEMU_BUILD`, `PYQEMU_PKGDIR` (`<build>/pyqemu`), `PYQEMU_TARGET`
  (e.g. `arm`) and `PYQEMU_MODULE` (`qemu._qemu_<target>`);
- `PYQEMU_STATE_DIR`, the catalogue user state root (`$XDG_STATE_HOME/qemu`
  when absolute, else `~/.local/state/qemu`, created if missing; the
  same root `InputCache.user()` uses, D22);
- `PYQEMU_LINK_GENDIR`, the build tree for the generated link schema
  (D33).

`PYQEMU_LOG_LEVEL` (`DEBUG`..`CRITICAL`) configures the root logger to
stderr; unset leaves logging untouched. The terminal is not redirected
or reconfigured (stdin/stdout/stderr stay attached); D80 console/chardev
setup (pty, socket or file chardev and terminal attachment) is the
target script's job, not the launcher's.

The script runs in the launcher process in a fresh `__main__` module,
like `python <target.py>`: `__name__ == '__main__'`,
`sys.argv == [<target.py>, *args]` with argv[0] as given, `__file__`
absolute and the script's directory first on `sys.path`. A normal return
exits 0, a script `SystemExit` value is the exit code (`sys.exit("text")`
prints to stderr and exits 1), another exception propagates with its
traceback and exits 1, and launcher errors print `pyqemu: error: ...`
and exit 2. Minimal script:

```python
import os
from pyqemu.board import Machine

TARGET = os.environ.get('PYQEMU_TARGET', 'arm')

def build(m):
    m.add_cpu('cortex-a15-arm-cpu')
    m.add_ram('sram', 0, 0x10000)

if __name__ == '__main__':
    with Machine.local(TARGET, build) as m:
        print(m.phase, hex(m.cpus[0].pc))
```

Tests: `tests/pyqemu/test_cli.py`, meson `pyqemu-cli` (pure Python, a
fake build tree and `_qemu_<target>` module; auto-target and ambiguity
cases) and `pyqemu-cli-<target>` (`Machine.local` in a real build pyvenv,
build auto-detected, target passed with `--target`, sanitizer checked).

## Pitfalls

- Never call `cpu_create`, `qdev_prop_set_*` or a `sysbus_*_and_unref`
  with `error_fatal` from a helper.
- An unrealized device left parented aborts at machine-ready.
- `qemu_exit_preconfig()` can still exit the pyqemu process: the
  `machine_run_board_init()` and `-device` paths use `error_fatal`; the
  U16 fixed argv avoids the option-driven ones. Overlapping ROMs and a
  confidential guest that is not ready are returned as an Error
  (`qemu:U117`, D28/D29): `construct()` raises `QEMUError`, and the
  half-built machine refuses run, resets and cold resets. The stock
  `x-exit-preconfig` QMP command stays fatal on a failure after machine
  creation started.
- `-preconfig` rejects `loadvm` and non-`defer` `-incoming`
  (`vl.c:2554-2561`).
- Cython typed memoryviews and generator expressions emit utility code
  that fails QEMU's `-Werror` flags (`-Wundef`, `-Wredundant-decls`,
  format attributes); `_qemu.pyx` avoids both.
- ASan runs use `detect_leaks=0` (`tests/pyqemu/test_lowlevel.py:23`);
  machine-lifetime RAM is a deliberate leak.

## Unverified

The U16 hook is built and tested on arm-softmmu only: the aarch64
machine-class count (111) is the shared +1, not built; `-preconfig`
with `-display none` and the GIL/BQL order under running vCPUs are
read, not tested. The F3-F6 pxdgen state for the headers U17 needs is
not checked. `qemu_exit_preconfig` linkability was checked on arm
only; its `machine_run_board_init()`/`-device` `error_fatal` exits
remain, while the ROM-overlap exit is returned (`qemu:U117`).
U18 is arm-softmmu only: the `destroy()` own-container/incoming-link/
non-bus-child limits and the `usize` property type are read, not
exercised, and hot-unplug is not implemented. The U18 pytest cases run
under the standalone ASan/UBSan pytest; the meson suite does not
include them.

## References

- `.agents/decisions.md` — D1, D4, D8, D11, D17, D20, D23, D25, D82
- [`high-level-api` usage guide](../workflows/high-level-api.md) — U20
  runnable example and recorded output
- [`binding-boundary.md`](binding-boundary.md) — layers, L3 surface
  (`:81-88`), process model, wrapper rules (`:215-227`)
- [`pyqemu-adoption-plan.md`](pyqemu-adoption-plan.md) — stage 3,
  M1-M4 (`:302-309`), D20 (`:340-342`), R7-R11
- [`multi-instance-isolation.md`](multi-instance-isolation.md) — D1
  consequences
- `pyqemu/qemu/_qemu.pyx`, `pyqemu/qemu/main-shim.c`,
  `pyqemu/qemu/meson.build`, `pyqemu/process.py`
- `pyqemu/cli.py`, `pyqemu/__main__.py`, `tests/pyqemu/test_cli.py` —
  launcher CLI (section 10)
- `tests/pyqemu/qom_object.py`, `test_lowlevel.py`, `prototype.py`
- `docs/devel/qom.rst`, `qdev-api.rst`, `reset.rst`, `memory.rst`
- `system/vl.c`, `system/runstate.c`, `hw/core/machine.c`,
  `hw/core/null-machine.c`
