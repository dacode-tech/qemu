# pxdgen: generating the Cython .pxd trees

## When to use

Before running `ninja pxdgen`, changing
`scripts/pxdgen-headers.txt` or `scripts/pxdgen-glib-2.0.txt`, adding a
header or an external-library tree, or investigating a generated tree
whose contents moved. The output rules are in
[`pxdgen-contract.md`](../patterns/pxdgen-contract.md); the library
recipe is in
[`pxdgen-external-libraries.md`](../patterns/pxdgen-external-libraries.md);
the generator's defect register is
[`pxdgen-refactor-plan.md`](../patterns/pxdgen-refactor-plan.md).

## What gets generated

`ninja pxdgen` is a gated alias under the QEMU build system; it is
never part of the default build. Since D30 option B (`qemu:U158`) it
writes three kinds of tree, all build outputs:

| Output | Mode | Reference contents |
|---|---|---|
| `<build>/pxd/common/` | QEMU headers outside `target/` (`common` and `system` classes), once per build | 24 `.pxd` files (23 before the U106 opt-in `hw/rtc/xlnx_zynqmp_rtc.pxd`) |
| `<build>/pxd-common.sha256` | the same run | one `sha256  path` line per file |
| `<build>/pxd/target-<arch>/` | QEMU headers under `target/<arch>/` (`system_target`), once per configured base arch that has one | 1 `.pxd` (`target/arm/cpu.pxd`) for `arm` |
| `<build>/pxd-target-<arch>.sha256` | the same run | one `sha256  path` line per file |
| `<build>/pyqemu/<library>/` | external library, once per build | 9 `.pxd` files for `glib-2.0` |
| `<build>/pxd-<library>.sha256` | the same run | one `sha256  path` line per file |

The base arch is the softmmu target's `TARGET_BASE_ARCH`, deduplicated:
`arm-softmmu` and `aarch64-softmmu` share `pxd/target-arm`. An arch with
no `target/<arch>/` manifest header gets no tree (no `pxd/target-i386`
today). There is no `pxd/<target>` tree and nothing is copied: a
consumer passes `-I <build>/pxd/common`, plus `-I
<build>/pxd/target-<base_arch>` when that tree exists, plus the library
roots. The `pxd/<name>.lock` files are the driver's swap locks. None of
the trees is committed (D2) or installed. `gmodule.pxd` is always
generated; only linking `libgmodule` follows `gmodule.found()`.

Meson exposes `pxdgen_common_tree`, `pxdgen_target_arch_trees` (base
arch -> tree), `pxdgen_target_trees` (softmmu target -> `[common,
target-<arch>?]`) and `pxdgen_library_trees`. Before U158 the layout was
one full `pxd/<target>` tree per softmmu target (`pxd-<target>.sha256`).

## Pinned inputs

The reference run (2026-12-12) used:

| Input | Value |
|---|---|
| pxdgen fork | `/media/2TB/mouse/qemu/pxdgen`, branch `fixes` @ `2afb78c` (U154 C11 anonymous members) on `547f46f` (U108) on `62a2ed6` (U148); the U7 README pin row is authoritative |
| LLVM / libclang | `/media/2TB/mouse/qemu/toolchains/llvm-23.1.7`; `libclang` at `<toolchain>/lib`, `clang` at `<toolchain>/bin/clang` |
| Python bindings | `<toolchain>/python/clang` (the matching tree) |
| Runner | `/media/2TB/mouse/qemu/toolchains/pxdgen-venv`: Python 3.14.4, Cython 3.3.2, pxdgen 1.1.1 (editable to the fork) |
| Host glib | 2.88.0 (the tree describes the host API; see D16) |
| QEMU | `791e4c4267` (the U7 pin; the source include content is unchanged through `dc1dec65b1`); the harness checks header/build content digests |
| Build | arm-softmmu, Meson 1.12.0, gcc 15.2.0 |

The old F5 absolute-path leak in the per-target tree is closed
(`qemu:U146`); the U62 run found no absolute host path in the trees or
stamps. Compare stamps only with the same fork pin and manifest, and
prefer the U7 harness's digests over a raw stamp. The glib tree has no
absolute paths.

## Configure

The `pxdgen` feature is disabled by default. Configure at least one
`*-softmmu` target; a user-mode-only build has no QEMU tree and
therefore no `pxdgen` alias.

```sh
mkdir -p /path/to/build-pxdgen
cd /path/to/build-pxdgen
/path/to/qemu/configure --target-list=arm-softmmu --disable-docs \
  --enable-pxdgen \
  --pxdgen-program=/media/2TB/mouse/qemu/toolchains/pxdgen-venv/bin/pxdgen \
  --pxdgen-libclang=/media/2TB/mouse/qemu/toolchains/llvm-23.1.7/lib
```

- `--enable-pxdgen` enables the Meson feature (`-Dpxdgen=enabled`).
- `--pxdgen-libclang` must be an absolute directory; `-Dpxdgen=enabled`
  without it is a configure error.
- `--pxdgen-program` is needed when the venv's `pxdgen` is not in
  `PATH`; otherwise `find_program('pxdgen')` fails.
- `compile_commands.json` is written at configure time; reconfigure
  after changing the toolchain or the target list.
- The default build graph is unchanged; the `pxdgen` targets are
  `build_by_default: false` and `build_always_stale: true`.

The reference gate tree is `/media/2TB/mouse/qemu/qemu-u79-build`
(source = the main checkout, arm-softmmu, `-Dpxdgen=enabled`). It was
generated before U158 and still has the old `pxd/arm-softmmu` layout;
`pxd/common` + `pxd/target-arm` of a fresh tree overlay it byte for
byte (U158). The U158 three-target tree is
`/media/2TB/mouse/qemu/qemu-wt-u158-build`.
- Reconfiguring a pre-U158 build directory keeps the old
  `pxd/<target>/` trees and `pxd-<target>.sha256` stamps; nothing uses
  them after the layout change. Remove them or start a fresh build tree
  when comparing stamps.

## Generate

```sh
ninja -C /path/to/build-pxdgen pxdgen
```

The alias expands to one common run, one target run per base arch with
a `target/<arch>/` header, and one library run:

```sh
# common (once per build): headers outside target/, no --arch
scripts/pxdgen-gen.py --pxdgen <venv>/bin/pxdgen --libclang <llvm>/lib \
  --compdb <build>/compile_commands.json \
  --manifest scripts/pxdgen-headers.txt --scope common \
  --source-root <src> --build-root <build> \
  --output-dir <build>/pxd/common --stamp <build>/pxd-common.sha256 \
  --class=common=... --class=system=...

# per base arch: headers under target/<arch>/
scripts/pxdgen-gen.py ... --manifest scripts/pxdgen-headers.txt \
  --scope target --arch arm \
  --output-dir <build>/pxd/target-arm --stamp <build>/pxd-target-arm.sha256 \
  --class=system_target=...

# library
scripts/pxdgen-gen.py ... --library glib-2.0 \
  --spec scripts/pxdgen-glib-2.0.txt \
  --output-dir <build>/pyqemu/glib-2.0 --stamp <build>/pxd-glib-2.0.sha256 \
  --class=common=... --class=system=...
```

The exact `--class` values are built from `pxdgen_classes` in
[`meson.build`](../../../meson.build). A class names an anchor
translation unit, the library prefix of its `compile_commands.json`
entry, and the defines it must (`+`) or must not (`!`) be compiled
with:

| Class | Anchor | Output prefix | Defines |
|---|---|---|---|
| `common` | `qom/object.c` | `libqom.a.p/` | `!CONFIG_SOFTMMU`, `!COMPILING_SYSTEM_VS_USER`, `!CPU_DEFS_H`, `!COMPILING_PER_TARGET` |
| `system` | `system/vl.c` | `libsystem.a.p/` | `+CONFIG_SOFTMMU`, `+COMPILING_SYSTEM_VS_USER`, `!CPU_DEFS_H`, `!COMPILING_PER_TARGET` |
| `system_target` | `target/<arch>/cpu.c` | `libsystem_<arch>.a.p/` | `+CONFIG_SOFTMMU`, `+COMPILING_SYSTEM_VS_USER`, `+CPU_DEFS_H`, `+TARGET_ARCH_PREFIX=target_<arch>`, `!COMPILING_PER_TARGET` |

A class must resolve to exactly one matching flag set; zero or several
is an error that prints the candidates. `system_target` is passed only
to the target run of its base arch. `--scope` selects the headers:
`common` the lines outside `target/` (and rejects `--arch`), `target`
the lines under `target/<arch>/` (and requires `--arch`), `all` (the
default, kept for compatibility, not used by Meson) both in one tree.
A run whose scope selects no header is an error. The class check is
per selected header. Configure rejects a manifest line under `target/`
whose class is not `system_target`, and the reverse.

The generator driver runs pxdgen in file mode, one header at a time,
`-j 1`. For the QEMU tree it passes `-i qemu/osdep.h`; for a library it
rebuilds the umbrella context with `-i` (see the external-libraries
note). Both pass the class's include paths, the `-P` roots (the
source/build roots for QEMU, the library roots for a library), the
clang resource include directory, the defines, and `--clang-arg` for
the flags the old CLI cannot parse. It fails on a
non-zero exit or on any `[Clang] Error/Fatal` line even if the tool
exits 0; it forwards non-diagnostic stderr on success, so the dropped
macro report and the `Parsing` lines stay visible in the build log. It
writes into a staging directory, holds a lock on `<output>.lock`, and
renames the tree into place; the stamp is written last.

## Manifests and the glib spec

`scripts/pxdgen-headers.txt` is `header=class[,flag]`, one line per
header. The grammar is strict (`qemu:U195`): blank lines and lines
whose first non-blank character is `#` are ignored; an inline `#`, a
line without exactly one `=`, an empty header and a header listed twice
(even with the same value) are errors. Whitespace around the header,
the value and the comma is accepted. Configure (the `fs.read()` parse
in `meson.build`, not `keyval`) and the build (`parse_manifest()` in
`scripts/pxdgen-gen.py`) reject the same lines; where a line breaks both
a grammar rule and a class/flag rule the reported reason can differ.
`.agents/tests/pxdgen/test_manifest_grammar.py` pins the agreement.
The only flag is
`defines`, which adds `pxdgen -f defines`; object-like constant macros
become typed `const` declarations, and function-like, empty,
non-constant and unsupported macros are dropped with a warning.
`include/hw/core/registerfields.h=system,defines` produces 39
warnings (38 function-like and one empty) and an empty `extern` block.
With the empty include guards of `unimp.h` and of the opt-in
`xlnx-zynqmp-rtc.h` (U106) the common run prints 41 warnings (40
before U106); that noise is intentional.

The `A_*`/`R_*`/`_SHIFT`/`_LENGTH`/`_MASK` register constants come
only from the device headers in the manifest's "Device register maps
(opt-in)" group (D24): today
`include/hw/rtc/xlnx-zynqmp-rtc.h=system,defines` (`qemu:U106`). Opt a
device in one header at a time, with a U7 fixture; production scope is
not every device.

`scripts/pxdgen-glib-2.0.txt` is `key=value`, keys `class`,
`umbrella`, `header`, `define` and `exclude`, with exactly one class.
It is consumer-scoped: only the listed headers become `.pxd` files,
plus any header a generated file cimports. Add a header and, if
needed, an umbrella when the bindings start using more of glib. See
[`pxdgen-external-libraries.md`](../patterns/pxdgen-external-libraries.md).

## Editing rules

- **D2/D10: the tree is an output.** Never hand-edit a generated tree,
  never commit it, and never patch it in the build directory. A
  missing or wrong declaration is a generator defect: add a minimal
  synthetic header to
  [`.agents/tests/pxdgen/`](../../tests/pxdgen/README.md), reproduce it
  against the pinned fork, fix the fork, update the pin and regenerate
  the goldens with `run.py regen`, review the diff, then rerun
  `ninja pxdgen`. The 2025 `hw/boards.pxd` edits are regression
  fixtures, not a workaround.
- **A manifest/spec change is source.** Review it and regenerate; the
  stamp diff is the review artifact.
- **D15: directory mode's scope is the main header.** A pxd re-declares
  what it uses from other project headers locally; only standard-library
  imports are cimported. The library mode still follows a cimport into
  the tree.
- **D16: the glib tree is the host API.** QEMU's floor
  (`GLIB_VERSION_2_66` and the poisoned names in
  `include/glib-compat.h`) is enforced when the consumer C is compiled
  under `qemu/osdep.h`, not in the tree. The hand-written wrapper layer
  must not call or re-export poisoned or post-2.66 names.

## Verify

1. **Repeatability.** Run `ninja pxdgen` twice and hash the stamps:

   ```sh
   ninja -C <build> pxdgen
   sha256sum <build>/pxd-common.sha256 <build>/pxd-target-arm.sha256 \
     <build>/pxd-glib-2.0.sha256
   ```

   The reference values (U158, fork `2afb78c`) are
   `7fa1e883c1900cda8969e675413338d012e74df73f5dacc725c9a78bf5bec9fd`
   (common, 23 pxds; equal to the old x86_64 per-target stamp),
   `f72a3d5311f9e0ccfdc3fce3541106f227f5fc73d5301ebfe1bbd5801a97c081`
   (target-arm, 1 pxd) and
   `f38d2d94c104bde0dbab525426a7f1ea432874711cb672d09709a517edc5026b`
   (glib, 9 pxds). These are history: since `qemu:U106` the common
   tree has 24 pxds (the opt-in `hw/rtc/xlnx_zynqmp_rtc.pxd`), so the
   common stamp differs from the U158 value; no new reference stamp
   has been recorded yet. The common and target-arm stamp lines together,
   sorted with `LC_ALL=C sort -k2`, are the old per-target
   `pxd-arm-softmmu.sha256` (`e98bb72e...` after U154):

   ```sh
   LC_ALL=C sort -k2 <build>/pxd-common.sha256 <build>/pxd-target-arm.sha256
   ```

   The old F5 source-path cause is closed by `qemu:U146`; U62 and U158
   found no absolute host path.
2. **Overlay against a pre-U158 per-target tree** (layout changes only):

   ```sh
   O=$(mktemp -d); cp -r <build>/pxd/common/. <build>/pxd/target-arm/. $O/
   diff -r $O <old-build>/pxd/arm-softmmu       # rc 0, 24 files
   ```

   Since `qemu:U106` the overlay has a 25th file,
   `hw/rtc/xlnx_zynqmp_rtc.pxd`, that a pre-U158 tree does not have;
   expect only that `Only in` line (rc 1).
3. **U7 fixtures.**

   ```sh
   python3 .agents/tests/pxdgen/run.py
   ```

   About 100 s; the runner is pin-checked and uses the venv
   interpreter. The current baseline and recorded runs are in
   [`tests/pxdgen/README.md`](../../tests/pxdgen/README.md) (U64:
   PASS=385 SKIP=6 XFAIL=23). Concurrent runs need distinct
   `PXDGEN_SCRATCH` roots.
4. **External-library harness.**

   ```sh
   B=<build> sh .agents/tests/pxdgen/u97/run.sh \
     $(mktemp -u /tmp/opencode/u97-run.XXXX)
   ```

   `B` must be a configured `-Dpxdgen=enabled` tree whose source is
   this checkout, with `ninja pxdgen` already run (the stub cimports
   from `pxd/common`). It checks two
   generations, the stamp, the file list, `declcheck` (8 pxds, 419
   expected, 0 missing, 0 unexpected), the Cython/C stub under
   `qemu/osdep.h`, and the poison rejection. The README's
   `qemu-u97-build` path is historical; the U79 gate tree is current.
5. **Survey tree.** The U63 `genext.py` + `declcheck.py` recipe checks
   the 80-pxd glib survey; the production tree is 8 pxds. The exact
   rerun is in
   [`tests/pxdgen/u63/README.md`](../../tests/pxdgen/u63/README.md).
6. **Style.** For a change to `meson.build`, `scripts/pxdgen-gen.py`
   or a manifest, run `scripts/checkpatch.pl --no-signoff <patch>`.
7. **Docs only.** Check the relative links and rerun `ninja pxdgen`;
   no code gate applies.

## Common failures

| Symptom | Cause / fix |
|---|---|
| `pxdgen not found` | not in `PATH`; pass `--pxdgen-program=<venv>/bin/pxdgen` |
| `pxdgen requires -Dpxdgen_libclang=DIR` | the path is relative or missing; it must be an absolute directory |
| `class X: no entry matches` / `N entries match` | the anchor's compdb flags changed or are ambiguous; read the printed candidates and the class's `+`/`!` defines |
| `pxdgen failed ... N clang errors` | any `[Clang] Error/Fatal` is fatal even at rc=0; the header's context is wrong (F4/F5 or a bad manifest line) |
| `no header in scope ...` | a `--scope common`/`--scope target --arch A` run selects no manifest line; Meson only creates a target run for an arch with a `target/<arch>/` header |
| `pxdgen-headers.txt:N: inline comment` / `expected header=class[,flag]` / `duplicate header H` | configure or `pxdgen-gen.py`: line N breaks the strict manifest grammar; move the comment to its own line, use exactly one `=` with a non-empty header, list each header once |
| `only the headers under target/<arch>/ have the class system_target` | configure: a manifest line's path and class disagree; keep `system_target` exactly for `target/<arch>/` headers |
| `pxdgen wrote nothing` | a header with no declarations; only library mode allows empty members; use a header that declares something or an `exclude` |
| stamp changes on a no-op run | the fork pin changed, or a manifest/spec changed; the old F5 source-path cause is closed by U146; diff the stamp |
| 41 `dropped macro` lines | 39 from `registerfields.h`, one each from `unimp.h` and `xlnx-zynqmp-rtc.h` (U106; 40 before); the driver forwards them by policy (U79) |

## Known limitations

- Open generator defects: the s06/s08 bitfield and variadic shapes
  (F9), F10/C++ templates (`qemu:U67`), the `const` drop (`qemu:U98`),
  the type-level recipe check (`qemu:U99`), the library-mode cimport
  closure and `bin/clang` derivation (`qemu:U100`), the depfile
  (`qemu:U69`), the pre-existing named anonymous-type field in a named
  record (`qemu:U161`) and the U155/U156 test/cleanup notes
  (`qemu:U162`). U92 (bare struct), U108 (referenced anonymous enum),
  U154 (C11 anonymous members) and U155/U156 (the hoisted
  anonymous-typed field and the C++ silent drop) are closed. The U7 coverage gap for eight
  manifest headers is `qemu:U157`; the u97 expected-files debt is
  `qemu:U159`.
- The old per-target stamp source-path dependence (F5) is closed by
  U146. The glib tree is host-glib-versioned; regenerate it on a
  different host, do not copy it between hosts.
- The U97 harness's example build tree was removed; use the U79 gate
  tree or configure a fresh one.

## References

- [`pxdgen-contract.md`](../patterns/pxdgen-contract.md) — output contract and decisions
- [`pxdgen-refactor-plan.md`](../patterns/pxdgen-refactor-plan.md) — defect ids and stages
- [`pxdgen-meson-flags.md`](../patterns/pxdgen-meson-flags.md) — flag source and compile classes
- [`pxdgen-meson-integration.md`](../patterns/pxdgen-meson-integration.md) — Meson integration
- [`pxdgen-external-libraries.md`](../patterns/pxdgen-external-libraries.md) — glib tree and link set
- [`.agents/tests/pxdgen/README.md`](../../tests/pxdgen/README.md) — U7 fixtures and pins
- [`.agents/tests/pxdgen/u63/README.md`](../../tests/pxdgen/u63/README.md) — survey recipe
- [`.agents/tests/pxdgen/u97/README.md`](../../tests/pxdgen/u97/README.md) — library-mode harness
- [`scripts/pxdgen-gen.py`](../../../scripts/pxdgen-gen.py) — the generator driver
- [`scripts/pxdgen-headers.txt`](../../../scripts/pxdgen-headers.txt) — QEMU header manifest
- [`scripts/pxdgen-glib-2.0.txt`](../../../scripts/pxdgen-glib-2.0.txt) — glib library spec
- [`qemu-build-and-test.md`](qemu-build-and-test.md) — build trees and test gates
- [`.agents/decisions.md`](../../decisions.md) — D2, D10, D13, D16