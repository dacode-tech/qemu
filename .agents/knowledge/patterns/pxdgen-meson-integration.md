# pxdgen Meson integration

Store: `qemu:U9` · Epic: E2 · Decisions: D12, D13, D30 · Status: option A implemented and closed at `9f31bdf8de` · 2026-12-06; tree layout changed to D30 option B by `qemu:U158` · 2026-12-12

## When to Use

Read before implementing the gated Meson integration selected by D12,
and with `pxdgen-meson-flags.md` (U53) for the flag source. This note
is an analysis, not an implementation; the option name, the mechanism
and the driver entry point are open.

## What exists

- **O/I `genh`** — the generated-header order list at `meson.build:53`;
  appended at `:3474`, `:3600`, `:3620`, `qapi/meson.build:129`,
  `trace/meson.build:24,42,65,90`, `ui/meson.build:24`,
  `ui/shader/meson.build:9`. It holds `custom_target`s and the
  `config-host.h` `File` (`:3527`).
- **I `config_target_h` / `config_devices_h`** — per-target
  `configure_file` headers at `:3263`, `:3424`, `:3455`, `:3469`.
- **I `qemu_common_flags`** — the `-D` list at `:365`; include
  directories are literals in `add_project_arguments` at `:803-821`
  and `:959`, not a reusable collection.
- **I class defines** — Meson lists: `:4178` (user), `:4186`
  (system), `:4249` (`target_c_args`), `:4251`
  (`target_system_c_args`), `:4399`/`:4424` (per-target).
- **I `rust/bindings/meson.build:11-32`** — `wrapper.h` +
  `configure_file(command, depfile)` + `keyval.load`, gated by
  `have_rust` (`:4307`); one class only.
- **I `run_target('sparse')`** at `:822-830` reads
  `compile_commands.json`; the option gate is `meson_options.txt:62`.
- **O** `include/meson.build` does not exist. `python_bindings` is the
  local commit `e23d22d143`, not upstream.

## The gap

- **O** the Rust `wrapper.h` set covers 7 of the 14 U7 headers; it
  misses `qemu/typedefs.h`, `hw/core/register.h`,
  `hw/core/registerfields.h`, `hw/core/boards.h`, `exec/memattrs.h`,
  `monitor/monitor.h`, `trace/control.h` and `target/arm/cpu.h`.
- **I** no collection carries a per-header compile class; dependency
  include directories are opaque in Meson.
- **O** passing a dependency object into a `custom_target` command is a
  Meson error; `get_variable(pkgconfig: ...)` gives one includedir
  only.
- **O** `compile_commands.json` is absent during `meson.build`
  evaluation, so a configure-time flags file cannot read it. A
  `depend_files` string pointing at it warns now and is a hard error in
  Meson 2.0.
- **O** `depends: genh` is rejected because `genh` contains a `File`;
  `input: genh` works for ordering.
- **O** a disabled feature skips `find_program`; enabled with the
  program missing fails configure; `build_by_default: false` plus an
  alias stays out of the default graph.
- **O** `keyval.load` accepts path keys such as `qom/object.h=common`,
  so it suits a class manifest.

## Selected shape (D13: option A)

1. A new `pxdgen` feature option (disabled) in `meson_options.txt`;
   regenerate `scripts/meson-buildoptions.sh` with
   `make update-buildoptions`.
2. When enabled: `find_program(driver, required: option)`; a `keyval`
   manifest `header=class` in the source; place the block after all
   subdirs/targets near `:4646`.
3. A `custom_target` with `input: genh` (ordering only), the
   `compile_commands.json` path and the manifest; the driver maps the
   class anchor TU to `--clang-arg`; an `alias_target`; no default
   build.
4. A QEMU-side mapping script (for example `scripts/pxdgen-gen.py`)
   reads the compdb and the class manifest, maps each header's anchor
   TU to `--clang-arg`, and invokes the fork's `pxdgen` console script.
   The manifest and header set are QEMU source files, not `.agents/`
   paths; the generated tree lives under the build directory.
   `setup.py:34-35` already defines the `pxdgen` console entry point;
   the local venv needs `pip install -e` of the fork.
5. If the compdb dependency proves brittle, fall back to C as a
   convenience `run_target`; the U7 fixtures remain the byte-identity
   gate.

## Implementation (U9, committed at `9f31bdf8de`)

Files: `meson_options.txt:64-69`, `meson.build:4845-5066` (block) and
`:5263` (summary), `scripts/meson-buildoptions.sh` (regenerated),
`scripts/pxdgen-gen.py`, `scripts/pxdgen-headers.txt`, `MAINTAINERS`
(both scripts under "Meson", next to `scripts/check_sparse.py`).

- **Options**: `pxdgen` (feature, disabled); `pxdgen_program` (string,
  default empty = `pxdgen` from `PATH`, the `iasl`/`gdb` precedent);
  `pxdgen_libclang` (string, the absolute directory holding
  `libclang.so`; relative or missing is an error when enabled and
  silently disables an `auto` feature). A configure string, not the environment:
  Meson re-runs `find_program` on every automatic reconfigure, and
  **O** a `PATH`-only lookup failed `ninja pxdgen` after the manifest
  changed. The clang resource dir is `<libclang>/clang/*/include`
  (exactly one match or an error).
- **Collection**: `scripts/pxdgen-headers.txt` (`header=class[,flag]`,
  read by a strict `fs.read()` parse since `qemu:U195` (U9 used
  `keyval.load`), so editing it reconfigures; whole-line `#` comments
  only, no inline `#`, exactly one `=`, a non-empty and unique header,
  the same grammar as `parse_manifest()` in `scripts/pxdgen-gen.py`;
  each header is checked with `files()`). Classes live in
  `pxdgen_classes` in `meson.build`: anchor TU, `@<lib>.a.p/` output
  prefix and `+DEF`/`!DEF` signature; `system_target` is added per base
  arch as `target/<base_arch>/cpu.c` in `libsystem_<base_arch>.a.p/`.
  Headers under `target/<arch>/` are generated only for targets of that
  arch.
- **Target** (U9 original, superseded by U158): one
  `custom_target('pxdgen-<target>')` per softmmu target, tree in
  `<build>/pxd/<target>/`, stamp `pxd-<target>.sha256`.
- **Targets since D30 B (`qemu:U158`)**: `custom_target('pxdgen-common')`
  once (`--scope common`, classes `common`+`system`, tree
  `<build>/pxd/common/`, stamp `pxd-common.sha256`), and
  `custom_target('pxdgen-target-<arch>')` once per deduplicated
  `TARGET_BASE_ARCH` of the softmmu targets that has a manifest header
  under `target/<arch>/` (`--scope target --arch <arch>`, class
  `system_target` only, tree `<build>/pxd/target-<arch>/`, stamp
  `pxd-target-<arch>.sha256`). Each has `input: [manifest, genh]`,
  `build_by_default: false`, `build_always_stale: true` (header
  includes are not tracked). `pxdgen_target_trees[target]` is the list
  `[pxdgen_common_tree, pxdgen_target_arch_trees[arch]?]`;
  `alias_target('pxdgen')` covers common, the arch trees and glib.
  Configure rejects a manifest line whose `target/` path and
  `system_target` class disagree. `pyqemu_targets[target]` carries
  `base_arch`; `pyqemu/qemu/meson.build` passes `-I pxd/common`, `-I
  pxd/target-<base_arch>` when that tree exists, and the glib root.
- **Mapping** (`scripts/pxdgen-gen.py`, process boundary only): the
  anchor's compdb entry gives `-iquote`/`-I`/`-isystem`/`-idirafter`
  (flattened to `-I` in that order, Meson `*.p` dirs dropped), `-D`,
  then the resource dir and `-i qemu/osdep.h`; `-U`, `-include`,
  `-imacros`, `--sysroot`, `-target` and the preprocessing-visible
  flags (`-std=`, `-m*`, `-O*`, `-fPIE`, `-pthread`, ...) go through
  `--clang-arg`. Runs `-x c -j 1 -p <src>/include -P <src>/include -P
  <src> -P <build>`, `PYTHONHASHSEED=0`, `PYTHONDONTWRITEBYTECODE=1`.
  Joined `--sysroot=`/`--target=` are parsed; `-include`, `-imacros`,
  `--sysroot` and `-isysroot` values are made absolute against the
  compdb `directory`.
  The anchor entry is the one whose output is under the class prefix
  and whose defines match the signature (an anchor is compiled once per
  system arch and once per user target); zero or several distinct
  matches fail with the candidate list.
  It fails on a nonzero exit, any clang `Error`/`Fatal` diagnostic
  (the F8 rc=0 case), a header that writes nothing, or a duplicate
  output.
- **Staging**: `tempfile.mkdtemp` beside the tree, removed in
  `finally` (SIGTERM is turned into an exit; ninja's SIGINT raises
  `KeyboardInterrupt`); the swap into `pxd/<tree>/` and the stamp
  write run under `flock` on `pxd/<tree>.lock` (`<tree>` is `common`
  or `target-<arch>` since U158). Only SIGKILL leaves a `.<tree>-*`
  directory; it is never reused.

### Commands

```sh
# test-only tool install (outside the repo; writes the ignored
# scripts/pxdgen.egg-info into the fork)
V=/media/2TB/mouse/qemu/toolchains/pxdgen-venv
$V/bin/pip install --no-deps -e /media/2TB/mouse/qemu/pxdgen
echo /media/2TB/mouse/qemu/toolchains/llvm-23.1.7/python \
  > $V/lib/python3.14/site-packages/llvm-23.1.7-clang-bindings.pth

# enable (from an empty build dir)
../configure --enable-pxdgen \
  --pxdgen-program=$V/bin/pxdgen \
  --pxdgen-libclang=/media/2TB/mouse/qemu/toolchains/llvm-23.1.7/lib \
  --target-list=arm-softmmu --disable-docs
ninja pxdgen            # -> pxd/common/, pxd/target-arm/, pyqemu/glib-2.0/
                        #    and their pxd-*.sha256 stamps (U158 layout;
                        #    U9 wrote pxd/arm-softmmu/)

# disable: omit the option, or
../configure --disable-pxdgen ...   # or: meson configure -Dpxdgen=disabled
```

`--no-deps` keeps PyPI `clang` out; the `.pth` puts the 23.1.7
bindings that match the library on `sys.path`.

### Results (O, 2026-12-06)

- 14 headers; every pxd byte-identical to the U7 goldens (paths
  normalised), although the common class uses `qom/object.c` for all
  its headers and the pp flags now go through `--clang-arg`.
- Reproducible digest: `sha256sum pxd-arm-softmmu.sha256` (the stamp
  `ninja pxdgen` writes) = `92e0709b0ed238b9...` in `build-pxdgen`
  twice after `rm -rf pxd pxd-arm-softmmu.sha256`, in a second clean
  build dir `build-pxdgen2`, and for both `arm-softmmu` and
  `aarch64-softmmu` in `build-multi`. The earlier `440f7979...` was a
  different method (sha256 of `find . -type f | sort | xargs sha256sum`
  inside `pxd/arm-softmmu`, with `./` prefixes); it is also stable.
- Multi-target (`--target-list=arm-softmmu,arm-linux-user,aarch64-softmmu`):
  before the fix `ninja pxdgen` failed ("compiled with 2 different flag
  sets": `libsystem_arm.a.p/` and `libqemu-arm-linux-user.a.p/`); after,
  rc=0 and both trees are identical.
- Staging probe: stale `pxd/arm-softmmu.tmp` ignored; SIGINT to the
  ninja process group (rc 130) and SIGTERM to the script (rc 1) remove
  the staging dir and keep the previous tree. A running `pxdgen` child
  is not explicitly killed (it exits with the pipe), and only SIGKILL
  leaves a `.<target>-*` stage, which is never reused. Two concurrent
  runs on one output both exit 0 and the tree matches the stamp.
- Cython 3.3.2 + `gcc -fsyntax-only` (anchor flags,
  `-include qemu/osdep.h`) pass for a common stub (`qom.object`,
  `qapi.error`, `qemu.typedefs`, `trace.control`) and a system stub
  (`exec.memattrs`, `hw.core.register`).
- Default configure: `Program pxdgen skipped: feature pxdgen
  disabled`; `ninja -t commands qemu-system-arm` sorted is identical
  to a pristine `git archive ebb48febf3` build (2248 commands, werror
  aligned); `ninja -t commands all` differs only in source-path-mangled
  object names.
- The tree covers **14 of the 15** U7 headers.
  `include/hw/core/registerfields.h` is left out (comment in
  `scripts/pxdgen-headers.txt`): it is macro-only, pxdgen writes
  nothing without `-f defines`. Choice b is settled (b2) and
  implemented in the fork by `qemu:U70`; adding the header is
  `qemu:U55`.

### Fallback to option C

If the compdb read proves brittle, replace the `custom_target` with
`run_target('pxdgen', command: [pxdgen_gen, ...same args...])`, the
`sparse` precedent (`meson.build:823-830`); outputs are then
untracked and the U7 fixtures stay the byte-identity gate.

## Options

- **A. Gated `custom_target` reading the compdb at build time.**
  **Selected (D13).** Regeneration is tracked; staleness comes from the
  compdb string or `build_always_stale`. The closest to D12 "through
  Meson".
- **B. Record `{class: c_args}` beside the existing Meson lists.**
  Drift-free defines; include dirs still need the compdb; touches the
  upstream target loops.
- **C. `run_target` only** (the `sparse` precedent). Smallest diff; no
  tracked outputs or byte-identity enforcement.
- **D. Out-of-tree harness.** No `meson.build` change; conflicts with
  D12 unless relaxed.

Placement: one `if` block in the top-level `meson.build` or a new
subdir. Adding `include/meson.build` creates a file with no current
role.

## Upstream and dependency boundary

- **Scope (user, 2026-12-06):** this is a fork; upstream QEMU submission
  of the build-system changes is deferred and out of scope for the
  pyqemu work. The wrapper and Meson block are accepted for the fork;
  upstream-facing polish is postponed.
- Any new option is a configure-visible interface (`--enable-*`) and an
  upstream `meson.build` change; the `python_bindings` precedent is
  local, not upstream.
- pxdgen (GPL-3.0-or-later, unpackaged; console entry point at
  `setup.py:34-35`) plus pinned libclang 23.1.7 and its bindings is a
  new external build dependency. D13 signs it; the integration stays
  disabled by default.

## Open questions

1. The `pxdgen` feature option is selected. The libclang path/option
   form (environment vs a configure string) is fixed by the
   implementation.
2. A is selected; C is the fallback. The manifest lives in the QEMU
   source tree.
3. The driver is the fork's `pxdgen` console script invoked by a
   QEMU-side mapping script; the fork stays external.
4. Output tree per target/class: **settled by D30 option B
   (2026-12-12, `qemu:U158`)**: one common tree for the `common` and
   `system` classes, one `target-<base_arch>` tree for the
   `system_target` headers, overlaid through two Cython include roots,
   no copies.
5. `scripts/pxdgen-headers.txt` omits `hw/core/registerfields.h`; the
   policy is settled (b2, `qemu:U70`); adding it is `qemu:U55`.
6. Lower-stakes follow-ups: **settled 2026-12-07**: keep
   `pxdgen_program` (the configure option, not a machine-file
   `[binaries]` entry); keep one tree per target, reconsidering
   per-base-arch only if `qemu:U62` shows a material duplication cost
   (it did; superseded by D30 B, question 4);
   keep `build_always_stale`, with a depfile to be verified later
   (`qemu:U69`). Remaining: the anchor prefix depends on Meson's
   private `.a.p/` naming (the define signature guards it); `ninja
   clean` leaves `pxd/`. The stamp's checkout-path dependence (U8 F5)
   is closed by `qemu:U146`.

## Evidence

- Explorer report: `/tmp/opencode/u9-probe/report.md`; probe in
  `/tmp/opencode/u9-probe/mp`.
- `.agents/knowledge/patterns/pxdgen-meson-flags.md` — U53 flag source,
  five compile classes, derived set.
- `.agents/knowledge/patterns/pxdgen-contract.md` — U6 contract.
- `.agents/decisions.md` — D2, D10, D12.
- U7 fixtures: `.agents/tests/pxdgen/`.