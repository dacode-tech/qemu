# pxdgen trees across emulation targets (qemu:U62)

## When to Use

Before changing the pxd tree layout (one tree per configured target vs
one per base arch), before adding a `system_target` header, or when
checking whether the a1 local-re-declaration choice still holds across
the generated targets.

Measured 2026-12-12 with fork `547f46f` (U108) on source `dc1dec65b1`,
LLVM/libclang 23.1.7, Cython 3.3.2, gcc 15.2.0, Meson 1.12.0, on a
16-core host. Build tree `/media/2TB/mouse/qemu/qemu-u62-build`; full
scratch evidence `/tmp/opencode/u62/REPORT.md`. This date is before the
U154 fork pin; U154 changes the C11 anonymous-member rendering but not
the tree structure measured here.

## Result

Under the D10 compile classes each target tree is the common/system
set plus the `system_target` files of the target's `TARGET_BASE_ARCH`,
when the manifest lists one:

- the common/system set is target-independent and byte-identical across
  `arm-softmmu`, `aarch64-softmmu` and `x86_64-softmmu`;
- `arm-softmmu` and `aarch64-softmmu` share `TARGET_BASE_ARCH=arm` and
  the `libsystem_arm.a.p/target_arm_cpu.c.o` anchor, so their whole
  trees and stamps are identical (`diff -rq` rc 0);
- `scripts/pxdgen-headers.txt` lists only `target/arm/cpu.h` as
  `system_target`, so the x86 tree has no target pxd at all;
- 23 files are identical across all three trees, 1 is target-specific
  by design (`target/arm/cpu.pxd`), 0 are unexpected.

a1 holds for this target set: every tree cimports only `libc.*`, no
record is fully defined in more than one module, and cross-module
same-name pointer passing is accepted by Cython 3.3.2. The one common
header stub failure is `qemu:U92` (a bare `struct` rendered as
`ctypedef`) and is target-independent; F5/U154 does not surface in the
common set.

The duplicate cost is material in CPU but small in wall time: about
26 s of CPU per target, with the 23 common/system headers ~26 s and
`target/arm/cpu.h` ~1.9 s; `aarch64` repeats `arm` in full. Ninja runs
the three targets in parallel, so on this host the clean all-target run
is 29.5 s versus ~26.5 s for one serial target. The tree-layout choice
is `qemu:D30`; the user signed option B (common set once, plus
`system_target` per base arch) on 2026-12-12, implemented by
`qemu:U158` (below).

## D30 B implementation (qemu:U158)

Measured 2026-12-12 with fork `2afb78c` (U154), same toolchain and
host, build tree `/media/2TB/mouse/qemu/qemu-wt-u158-build`
(`arm-softmmu,aarch64-softmmu,x86_64-softmmu`).

- `ninja pxdgen` runs `pxdgen-common` once (`--scope common`, the 23
  `common`/`system` headers -> `pxd/common`), `pxdgen-target-arm` once
  for the shared base arch of arm and aarch64 (`--scope target --arch
  arm` -> `pxd/target-arm/target/arm/cpu.pxd`) and glib once. There is
  no `pxd/target-i386` (no manifest header) and no `pxd/<target>`.
- Stamps, identical over a fresh run, two reruns and a run after `rm
  -rf pxd pyqemu pxd-*.sha256`: `pxd-common.sha256` `7fa1e883...`
  (the U62 x86_64 per-target stamp, as expected), `pxd-target-arm.sha256`
  `f72a3d53...`, glib `f38d2d94...`.
- Overlay: `pxd/common` + `pxd/target-arm` copied into one directory is
  `diff -r` identical (24 files, no path normalisation) to the U79
  per-target `pxd/arm-softmmu` (fork `2afb78c`); the two stamps' lines
  sorted by path are the U79 `pxd-arm-softmmu.sha256` (`e98bb72e...`).
- Cost, generator runs serial on this host (driver CPU incl. pxdgen,
  user+sys): the pre-U158 driver gave 23.3 s (arm), 23.6 s
  (aarch64) and 21.7 s (x86_64), **68.7 s** for the three targets;
  U158 gives 21.6 s (common) + 1.7 s (target-arm), **23.2 s**. Saving
  45.4 s CPU (66 %), i.e. ~22 s per extra softmmu target, and it grows
  linearly with the target list. `ninja pxdgen` with glib, warm, is
  ~27 s CPU / ~22 s wall (was ~80 s CPU / ~30 s wall in U62 on
  `547f46f`). Wall time barely changes: the common run is the critical
  path either way.
- Consumers: `pyqemu/qemu/meson.build` passes `-I pxd/common`, `-I
  pxd/target-<base_arch>` when it exists, and the glib root. Checked:
  the arm extension (ASan/UBSan tree, `meson test --suite pyqemu` 8/8)
  and an x86_64-only extension (common root only; builds, imports,
  its pyqemu suite 2/2).

## Tree and stamp (U62 per-target layout, before D30)

| Tree | `.pxd` files | bytes | stamp sha256 (of `pxd-<t>.sha256`) |
|---|---|---|---|
| `pxd/arm-softmmu` | 24 | 173619 | `05ea2c54cfd9b12b706ac5d6d9d751aa767d160b0af5284c2684e4a1e8397b95` |
| `pxd/aarch64-softmmu` | 24 | 173619 | `05ea2c54cfd9b12b706ac5d6d9d751aa767d160b0af5284c2684e4a1e8397b95` |
| `pxd/x86_64-softmmu` | 23 | 124577 | `7fa1e883c1900cda8969e675413338d012e74df73f5dacc725c9a78bf5bec9fd` |
| `pyqemu/glib-2.0` | 9 | 28612 | `f38d2d94c104bde0dbab525426a7f1ea432874711cb672d09709a517edc5026b` |

Three runs (fresh, no-op rerun, after `rm -rf pxd pyqemu pxd-*.sha256`)
gave the same stamps and `diff -r`-identical trees. No generated file
contains an absolute `/media/` path in this run, so the stamps were
source-path independent here; the old F5 absolute-path leak is closed
(`qemu:U146`).

## Stub matrix

23 common/system modules (manifest classes `common` + `system`) plus
`target.arm.cpu` were checked with `gen_stub.py`, `cython -3 -I <tree>`
and `gcc -fsyntax-only -include qemu/osdep.h` under three profiles:
the manifest class anchor (`libqom.a.p/qom_object.c.o`,
`libsystem.a.p/system_vl.c.o`), the target `system_target` anchor
(`libsystem_arm.a.p/target_arm_cpu.c.o`; x86 has no `libsystem_i386`),
and the per-target `libqemu-<t>.a.p/target-info-def.c.o`.

| Target | cythonized | gcc class / target / per-target | failure |
|---|---|---|---|
| arm-softmmu | 24/24 | 22/23, 23/24, 23/24 | `hw.core.qdev_clock` |
| aarch64-softmmu | 24/24 | 22/23, 23/24, 23/24 | `hw.core.qdev_clock` |
| x86_64-softmmu | 23/23 | 22/23, 22/23, 22/23 | `hw.core.qdev_clock` |

The only failure is `s_hw_core_qdev_clock.c: 'ClockPortInitElem'
undeclared`: `include/hw/core/qdev-clock.h:115` defines a bare struct
and `qdev_clock.pxd:21` renders `ctypedef struct ClockPortInitElem`.
That is `qemu:U92`, now re-triaged high because a production manifest
header exposes it. The field probe also passed: 1037 fields on
arm/aarch64 and 669 on x86 (13 bitfields), except `qdev_clock`; the
cross-module assignment/argument probe passed on all three trees.

## Commands (U62 per-target layout, before D30)

These are the U62 per-target commands; D30/U158 replaced the layout
with `pxd/common` + `pxd/target-<base_arch>` (see the D30 section and
`.agents/knowledge/workflows/pxdgen.md`).

```sh
mkdir -p /media/2TB/mouse/qemu/qemu-u62-build
cd /media/2TB/mouse/qemu/qemu-u62-build
/media/2TB/mouse/qemu/qemu/configure \
  --target-list=arm-softmmu,aarch64-softmmu,x86_64-softmmu \
  --disable-docs --enable-pxdgen \
  --pxdgen-program=/media/2TB/mouse/qemu/toolchains/pxdgen-venv/bin/pxdgen \
  --pxdgen-libclang=/media/2TB/mouse/qemu/toolchains/llvm-23.1.7/lib
ninja pxdgen
diff -rq pxd/arm-softmmu pxd/aarch64-softmmu     # rc 0
diff -rq pxd/arm-softmmu pxd/x86_64-softmmu      # only "Only in arm-softmmu: target"
ninja -t commands pxd-arm-softmmu.sha256         # per-target driver argv
```

The stub and field drivers are scratch (`/tmp/opencode/u62/stubs.py`,
`fields.py`, `cnames.py`, `xmod/run.py`); they import
`.agents/tests/pxdgen/harness/gen_stub.py` and `derive_flags.py`
read-only. The durable harness commands are in
`.agents/tests/pxdgen/README.md`.

## Pitfalls

- **The x86 build has no target tree.** The manifest is the scope, not
  the generator. Adding `target/i386/cpu.h=system_target` fails class
  resolution: there is no `libsystem_i386` compile. An x86 target
  header needs a per-target class anchored in
  `libqemu-<target>.a.p/`, and `i386-softmmu` and `x86_64-softmmu`
  would then differ.
- **The arm/aarch64 identity is an anchor property.** It follows from
  `libsystem_arm` being compiled once per `TARGET_BASE_ARCH`, not from
  the target name. A future per-target class, or a
  `target/arm/cpu-param.h` macro the main-header scope starts to emit,
  would break it.
- **Wall time hides the duplication.** The 16-core host runs targets in
  parallel; CPU time and CI cost scale linearly with the number of
  softmmu targets. Use CPU time, not wall time, for the decision.
- **U7 covers all 24 manifest headers (U157, 2026-12-13).** The eight
  added fixtures are `q_clock`, `q_qdev_clock` (where U92 surfaced),
  `q_sysbus`, `q_unimp`, `q_address_spaces`, `q_system`, `q_runstate`
  and `q_reset`.
- The timings are one host, one sample, warm cache.

## References

- `scripts/pxdgen-headers.txt`, `meson.build` `pxdgen_classes`
- [`pxdgen`](../workflows/pxdgen.md), [`pxdgen-contract`](pxdgen-contract.md)
- [`pxdgen-meson-integration`](pxdgen-meson-integration.md), U9 option A
- `.agents/tests/pxdgen/README.md`, `qemu:U92`, `qemu:U157`, `qemu:D30`
- Scratch evidence `/tmp/opencode/u62/REPORT.md`