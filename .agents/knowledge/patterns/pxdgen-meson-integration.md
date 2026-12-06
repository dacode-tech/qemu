# pxdgen Meson integration

Store: `qemu:U9` · Epic: E2 · Decisions: D12, D13 · Status: option A selected, implementation in progress · 2026-12-06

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

- Any new option is a configure-visible interface (`--enable-*`) and an
  upstream `meson.build` change; the `python_bindings` precedent is
  local, not upstream.
- pxdgen (GPL-3.0-or-later, unpackaged, no `__main__`) plus pinned
  libclang 23.1.7 and its bindings is a new external build dependency.
  It needs explicit sign-off under D2/D12; the integration stays
  disabled by default.

## Open questions

1. The `pxdgen` feature option is selected. The libclang path/option
   form (environment vs a configure string) is fixed by the
   implementation.
2. A is selected; C is the fallback. The manifest lives in the QEMU
   source tree.
3. The driver is the fork's `pxdgen` console script invoked by a
   QEMU-side mapping script; the fork stays external.
4. Output tree per target/class remains open (contract choice f); use
   a build-directory layout for the first implementation.

## Evidence

- Explorer report: `/tmp/opencode/u9-probe/report.md`; probe in
  `/tmp/opencode/u9-probe/mp`.
- `.agents/knowledge/patterns/pxdgen-meson-flags.md` — U53 flag source,
  five compile classes, derived set.
- `.agents/knowledge/patterns/pxdgen-contract.md` — U6 contract.
- `.agents/decisions.md` — D2, D10, D12.
- U7 fixtures: `.agents/tests/pxdgen/`.