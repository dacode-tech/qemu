# Binding module boundary and shared-library split

Store: `qemu:U11` · Epic: E3 · Decision: D17 signed 2026-12-09 · Status:
user-reviewed 2026-12-09.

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
  whole/no-whole link proof, `qemu_main` supplied by the extension.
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

- the generated pxd tree is per target (`<build>/pxd/<target>`), and
  its flags/headers are target-specific;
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
close (the contract's first-binding reach). The L3 construction surface
(qdev/sysbus/irq/clock/chardev/`unimp`) is added by U13 and U5's M1
hook, not by U12.

The extension must supply the C `qemu_main` symbol that the linked QEMU
code expects (U51's link proof stubs it). Do not reuse the qemu-old
prototype's `cpdef public int qemu_main()` shape: it collides by name
with QEMU's `extern int (*qemu_main)(void)` declaration (U1 note). Keep
the Python-visible init entry point under a distinct name (for example
`pyqemu_init`) and define `qemu_main` only with QEMU's exact signature
where the linked object needs it.

### Link set

Use the U51 split:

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

- **C1:** a shared core `.so` plus per-target `.so`, one target selected
  per process. Needs stub separation (`stub_ss` duplicates `cpus_queue`
  and the BQL stubs), hidden visibility, guarded registration and an
  explicit target-info selection.
- **C2:** one multi-target extension modelled on upstream
  `multi_target_*`; still one target per process.
- **C3:** stay on A and accept duplicated code.

U33's goal (code dedup vs a later in-process multi-machine track) is the
open question for the user; in-process multi-machine remains U75 /
upstream-led. The current hazards: duplicate constructors/types on one
QOM table, two target-info types, the one-shot `tcg_target_initialized`,
and ~25k exported symbols without hidden visibility (U31).

### Ownership and errors

The raw pxd has no lifetime or error policy. The hand-written wrapper
layer (D11) must:

- track QOM ref/unref, borrowed vs owned pointers and the GIL;
- convert `Error **` and return conventions;
- never let an exception cross a C callback;
- not expose `error_fatal`/`error_abort`/`exit()` to Python;
- keep a process-level guard against a second machine/init.

The wrapper is U13/U16-U19 work, not U12. U12 proves the link, the pxd
tree, the glib floor and the `qemu_main`/symbol split.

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

- U33's goal is code dedup (C1/C2); in-process multi-machine stays
  U75/upstream. The U31 inventory supplies the shareable-vs-per-target
  set.
- The U5 machine-construction and DTS decisions are D18-D22 (signed
  2026-12-09); U12 does not depend on them.

## References

- [`qemu-global-state.md`](qemu-global-state.md) — U31 inventory
- [`pyqemu-adoption-plan.md`](pyqemu-adoption-plan.md) — U5 draft
- [`pxdgen-contract.md`](pxdgen-contract.md) — first-binding reach and D11
- [`pxdgen-external-libraries.md`](pxdgen-external-libraries.md) — glib tree and link set
- `.agents/decisions.md` — D1, D2, D11, D13, D16, D17
- `.agents/handover/E3.md` — U51/U12 context
- `meson.build` — `python_bindings`, `qemu-libs`