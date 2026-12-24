# Binding module boundary and shared-library split

Store: `qemu:U11` · Epic: E3 · Decision: D17 signed 2026-12-09, D23
(C1) signed 2026-12-09 and amended with the process-model guard ·
Status: user-reviewed 2026-12-09; U33 sections updated 2026-12-10.

## When to use

Before `qemu:U12`/`U13` and any change to the extension's link set, and
before `qemu:U33`/`U34` design the shared core or subprocess isolation.
It records the module boundary chosen by D17 and the evidence from
`qemu:U31` and `qemu:U5`.

## Decision (D17)

- **A was the bootstrap for U12.** One target-specific Cython extension
  per target, statically linking the U51 `qemu-libs` whole/no-whole set.
  The per-target pxd tree and the glib tree are Cython include roots.
  The hand-written wrapper layer owns lifetime and error conversion
  (D11). U12 is landed (`3e2892b8fb`).
- **C is the intended architecture.** A shared target-independent core
  plus per-target modules, for code dedup; U33 implements it after
  U31/U34. C shares code and read-mostly data; it does not by itself
  give two machines in one process. In-process multi-machine stays
  U75/upstream.
- **B is not taken.** A shared `libqemu-<target>.so` adds symbol
  visibility/ABI work without helping the first binding or D1's
  subprocess isolation.
- The module name and the minimal low-level surface are settled in this
  note (see "Module name and surface").

## Inputs

- `e23d22d143` (U51): `python_bindings`, PIC archives, `qemu-libs`, the
  whole/no-whole link proof, `qemu_main` supplied by the extension
  (historical: since U33 the shared core defines it).
- `d228c19a70` (U97) and the U63 survey: the consumer-scoped glib tree
  at `<build>/pyqemu/glib-2.0`, the `arch_deps` link set, the
  stub/poison proof, D16.
- [`qemu-global-state.md`](qemu-global-state.md) (U31): the TI/PT split
  and the subprocess-forcing set.
- [`pyqemu-adoption-plan.md`](pyqemu-adoption-plan.md) (U5 draft): the
  L3 construction surface and the L4 composition layer.
- D1 (subprocess first, hybrid later), D2 (external generator), D11
  (raw pxd, wrapper-owned lifetime/errors), D13 (per-target tree), D16
  (glib floor).

## The module

### One extension per target

The first module is `arm-softmmu`. Each target gets its own `.so`
because:

- the generated pxd roots differ per base arch (`<build>/pxd/common`
  plus `<build>/pxd/target-<arch>`, D30), and the `system_target`
  flags/headers are arch-specific;
- the QEMU archives are per target (`libqemu-<target>.a`, plus
  `common_<arch>`/`system_<arch>`/`stubs_<arch>` objects);
- linking two targets into one image is supported upstream
  (`multi_target_*`, `meson.build:4357-4360,4653-4659`), but running
  two targets in one process is not (U31).

The extension is built by Meson with `cython` and the QEMU
`python_bindings` library set. The Cython include path is the
per-target pxd root plus `<build>/pyqemu/glib-2.0`; the generated
trees stay include roots, not Python packages.

### Module name and surface

The chosen name (2026-12-09) is `qemu._qemu_<target>` (for example
`qemu._qemu_arm`): a `qemu` package whose per-target extension is
`_qemu_<target>`. It keeps the U12 `import qemu` spelling and
target-qualifies the extension. It is a namespace package (no
`__init__.py`): the build-tree `qemu` portion and the source
`python/qemu` portion merge, so both import in one process. The build
path must be first for `qemu._qemu_arm`; do not add an `__init__.py` to
the build package (that shadows `python/qemu`, and the smoke test
catches it). The `pyqemu` prefix remains the fallback if the clash
bites.

The low-level surface is the raw generated declarations (cimport only)
plus a thin C shim. It does **not** expose high-level Machine/Object
classes; those are D8/U16+. The first U12 module cimports
`qom.object`, `qemu.typedefs`, `qapi.error` and the glib tree. It
avoids `boards.h`, `target/arm/cpu.h` and `memory.h` until F4/F5/F6
close (the contract's first-binding reach). F4 closed in `qemu:U118`
(`hw/core/cpu.h` cimported) and F6 in `qemu:U119` (`system/memory.h`
cimported); `target/arm/cpu.h` (F5) is still not cimported. The L3 construction surface
(qdev/sysbus/irq/clock/chardev/`unimp`) is added by U13 and U5's M1
hook, not by U12.

The C `qemu_main` symbol that the linked QEMU code (GTK/SDL displays)
expects is defined in the shared core since U33
(`pyqemu/qemu/main-shim.c`, linked into `libpyqemu-core.so` next to its
users); historically (U51/U12) the extension supplied it. Do not reuse
the qemu-old prototype's `cpdef public int qemu_main()` shape: it
collides by name with QEMU's `extern int (*qemu_main)(void)` declaration
(U1 note). Keep the Python-visible init entry point under a distinct
name (for example `pyqemu_init`) and define `qemu_main` only with
QEMU's exact signature.

### Link set

Historical U12 split (option A, one static extension per target; U33
replaced it with the shared core below):

- **Whole-archive:** qom, authz, block, blockdev, crypto, io, migration,
  qemu-`<target>`, hwcore, chardev, event-loop-base, qmp, qemuui,
  qemuaudio.
- **No-whole-archive:** common, qemuutil, stubs_`<arch>`, libfdt,
  vduse, vhost-user.
- Plus the target's `arch_deps` + `target_stubs` + `python.dependency()`
  (U63/U97), and the pxd-order dependencies.

Every generated C compile includes `qemu/osdep.h` first (contract
section 2). The glib tree is consumed as `cimport glib.gslist` with
`-I <build>/pyqemu/glib-2.0`. `g_slist_sort` must become
`g_slist_sort_with_data` (D16).

### Process model

U31 shows the module is single-shot per process:

- A second `qemu_init` or machine aborts (`phase_advance`, the second
  `machine` child, one-shot compat/migration/AIO/CPU-feature
  initializers).
- `qemu_init` reaches `error_fatal` → `exit(1)`; Python must not run it
  on an error path it cannot tolerate. The wrapper must not call
  `error_fatal`/`error_abort`.
- The module takes over the main thread's main loop, the BQL and the
  signal dispositions; `exec_dir` resolves to the Python binary, so
  firmware/data paths need explicit `-L`/data-dir configuration.
- Importing the extension starts the `call_rcu` thread and atfork
  handlers. The parent package must be pure Python plus IPC and must not
  import `_qemu_<target>` before forking; use spawn/forkserver/exec
  (U34).

D1's subprocess-first model fits this: one machine per child, one main
loop per child, signals owned by the child, its own virtual clock and
icount state. In-process single-machine use is acceptable only if it
owns the process-level resources above.

**Process-model guard (D23 amended, U33).** One target per process. The
first imported `qemu._qemu_<target>` selects its target
(`pyqemu/qemu/target-select.c`, `target_info_qom_set_target_info`).
Importing a second target's extension raises `ImportError` naming the
selected target, but that is a diagnostic, not a recovery: the second
extension's constructors have already registered into the shared core,
so the process is poisoned. Neither extension may be used afterwards;
the caller reports the error and exits, and a machine child that hits
it exits. `tests/pyqemu/one_target.py` reads the first target before
the second import and touches no QEMU state after it.

**Shared RAM across children (D60, D70, U356).** The coordinator owns
each `pyqemu.shared.SharedMemory` memfd (`os.memfd_create` with
`MFD_CLOEXEC`, `os.ftruncate`); `Machine.spawn(shared_memory=)` adds the
fds to the child's `pass_fds` and the config JSON carries `{name, fd,
offset, size}` per window. The child owns its inherited copy and closes
it in `_child_main` once the construction ended (success or failure);
`pyqemu_board_add_region(RAM_FD)` maps a `qemu_dup_flags(fd,
O_CLOEXEC)` duplicate that the RAM block owns (closed by
`reclaim_ramblock()`; closed by the helper itself when the init fails).
Closing the coordinator's memfd never unmaps a child. No cross-process
atomics (D71); the migration blocker and the explicit code flush are in
`high-level-api.md` (Memory). The core objects
(`pyqemu/qemu/meson.build`, `pyqemu-core-objs`) are compiled with
libsystem's `-DCONFIG_SOFTMMU -DCOMPILING_SYSTEM_VS_USER`, so
`pyqemu-board.c` can include `exec/translation-block.h` for
`tb_invalidate_phys_range()`.

### Shared-library split (D17 option C, U33)

U31's classification:

- **TI:** libqom, libqemuutil, libhwcore, libsystem, common_all,
  libmigration, libblock, libblockdev, libqmp, libchardev, libui,
  libaudio. They hold almost every blocking global; sharing their code
  is fine, sharing their data means one QOM world/machine phase/memory
  map/CPU list/BQL/main loop/TCG context.
- **PT:** libqemu-`<target>`, `system_<arch>`, `common_<arch>`,
  `stubs_<arch>`, `specific_ss`; target TCG globals, target-info,
  accelerator state, board/SoC statics, per-target QOM types.

Option C is therefore code dedup, not in-process multi-machine.
Viable U33 shapes:

- **C1 (selected, D23):** a shared core `.so` plus per-target `.so`,
  one target selected per process. Needs stub separation (`stub_ss`
  duplicates `cpus_queue` and the BQL stubs), an export policy, guarded
  registration and an explicit target-info selection. (The U31 wording
  "hidden visibility" is historical; U33 applies the policy at link
  time, see below.)
- **C2:** one multi-target extension modelled on upstream
  `multi_target_*`; still one target per process.
- **C3:** stay on A and accept duplicated code.

D23 settled U33's goal as code dedup; in-process multi-machine remains
U75 / upstream-led.

#### As implemented (U33)

- `pyqemu/qemu/meson.build` builds `libpyqemu-core.so` from libqemuutil
  without `stub_ss`, the TI libraries (qom, event-loop-base, authz,
  crypto, io, migration, block, blockdev, qmp, chardev, hwcore, audio,
  ui), the `common_all`/`libsystem` objects that every built target
  selects, and libfdt/libvduse/libvhost-user linked whole. Each
  extension links its glue (Cython + `target-select.c`), its own
  `qemu-<target>` objects, `common_<arch>`/`system_<arch>` objects and
  the `common_all`/`libsystem` objects only it selects, then the core,
  then `stubs_<arch>` and a separate `pyqemu-stubs` archive (`stub_ss`).
- Export policy: the PIC objects are shared with `qemu-system-*`, so
  instead of `-fvisibility=hidden` the core and each extension get a
  generated GNU ld version script (`pyqemu/qemu/pyqemu-symbols.py`)
  plus `-Bsymbolic`. The core exports only what extensions reference
  (~1.4k of ~27k globals); an extension exports `PyInit_<module>` and
  the ~120 symbols the core leaves to it (14 per-arch functions such as
  `arm_set_cpu_on`/`gicv3_cpuif_update`, the rest stubs such as
  `kvm_allowed`). The core is linked with undefined symbols
  (`b_lundef=false`); a generated `-Wl,-u` @file makes the extension
  link pull those stubs, real definitions first.
- ELF + GNU-compatible linker (ld.bfd/gold/lld/mold) and `nm` are hard
  requirements; elsewhere the top-level `meson.build` warns and does not
  build the extension.
- Registration: each process registers the same QOM types as its
  `qemu-system-<target>`; `tests/pyqemu/qom_init.py` checks no
  duplicate and the machine class count (arm 96, aarch64 110 = the
  `-machine help` list without alias lines).
- `tcg_target_initialized` is untouched: one target per process.
- Tests (`--suite pyqemu`): `pyqemu-smoke-<t>`, `pyqemu-symbols-<t>`
  (`tests/pyqemu/check_symbols.py`: exports, cross duplicates, no stub
  member in the core objects, back-references), `pyqemu-qom-init-<t>`,
  `pyqemu-one-target-<a>-<b>`.

### Ownership and errors

The raw pxd has no lifetime or error policy. The hand-written wrapper
layer (D11) must:

- track QOM ref/unref, borrowed vs owned pointers and the GIL;
- convert `Error **` and return conventions;
- never let an exception cross a C callback;
- not expose `error_fatal`/`error_abort`/`exit()` to Python;
- keep a process-level guard against a second machine/init.

The wrapper is U13/U16-U19 work, not U12. U12 proved the link, the pxd
tree and the glib floor; U33 the shared core and symbol split.

## Verification

U12's acceptance:

```sh
ninja -C <build> pyqemu-arm-softmmu
PYTHONPATH=<build>/pyqemu python3 -c 'import qemu._qemu_arm'
./run meson test -C <build> --suite pyqemu
```

Cython comes from `CYTHON=<venv>/bin/cython`; a missing Cython warns
and cross builds skip the module. Also reuse the U97 harness's
stub/poison shape (glib cimports, `GSList` pass-through,
poison/post-2.66 rejection) and the U51 `cc -shared --no-undefined`
link proof. The first module should be tested in a child process, not
in the parent that may fork later.

## Open items

- U33 (C1) follow-ups: MAINTAINERS entries for `pyqemu/` stay a
  fork-only follow-up; the arm-only `libsystem` objects in the core
  (arm_gicv3*, imx6_src, iotkit-sysctl) could move to the extensions to
  drop the 14 per-arch back-references; non-ELF hosts are unsupported;
  the machine-class counts in `tests/pyqemu/meson.build` follow the
  Kconfig defaults. In-process multi-machine stays U75/upstream.
- The U5 machine-construction and DTS decisions are D18-D22 (signed
  2026-12-09); U12 does not depend on them.

## References

- [`qemu-global-state.md`](qemu-global-state.md) — U31 inventory
- [`pyqemu-adoption-plan.md`](pyqemu-adoption-plan.md) — U5 draft
- [`pxdgen-contract.md`](pxdgen-contract.md) — first-binding reach and D11
- [`pxdgen-external-libraries.md`](pxdgen-external-libraries.md) — glib tree and link set
- `.agents/decisions.md` — D1, D2, D11, D13, D16, D17, D23
- `.agents/handover/E3.md` — U51/U12 context
- `meson.build` — `python_bindings`, `qemu-libs`, `pyqemu_targets`
- `pyqemu/qemu/meson.build` — shared core, extensions, symbol policy
