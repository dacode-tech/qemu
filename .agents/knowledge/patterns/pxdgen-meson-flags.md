# pxdgen flags from the Meson build

Store: `qemu:U53` · Epic: E2 · Status: reviewed 2026-12-07 · 2026-12-07

## When to Use

Read before `qemu:U7` (fixtures) and `qemu:U9` (build integration).
D10 fixes the flag source: the include paths and defines come from the
configured QEMU Meson build, not from hand-maintained profiles. This
note records the source, the filters, the compile classes, the derived
flag set and the U9 options. D12 settled the per-header class manifest
and `--clang-arg`; D13 settled the build-integration mechanism
(option A).

## What this does and does not solve

- **O:** on the five key headers the Meson-derived flag set produces
  pxds byte-identical to the U6 **minimal** profile (U23). It makes the
  inputs reproducible; it does **not** fix the current cimport
  failures. Those remain generator defects F1-F8 plus the separate
  `-r -w` and forced-include (`-i`) choices.
- **O:** the U52 **recovered** profile differs from U23 because of
  `-r -w`, the 37-header `-i` set and `COMPILING_PER_TARGET`, not
  because of build include paths or defines.
- The build has **five compile classes per target**; there is no single
  "arm-softmmu flag set". D12 settles the class per pxd tree as a
  per-header manifest.

## Flag source

Four candidates were tested on the clean scratch tree (git archive of
`b2ca7c09f3`, configured for `arm-softmmu`; Meson 1.12.0, ninja
1.13.2, gcc 15.2.0, glib 2.88.0, pixman 0.46.4):

| Source | Finding | Use |
|---|---|---|
| `compile_commands.json` | **O:** written by Meson at configure time, before any build: 6,241,037 B, 3,210 entries (3,209 C, 1 C++). Byte-identical to `ninja -t compdb c_COMPILER cpp_COMPILER`. | **Recommended**: stable schema, no build needed, expands response files |
| `ninja -t compdb` | **O:** without rule names returns 4,146 entries including custom commands; without `-x` emits `@file.rsp` paths that do not exist before a build. | Second; always pass `-x` |
| `meson introspect --targets` | **O:** 875 targets, one `parameters` list per Meson target, not per source; `-m64` is in the `compiler` field. | Stable keys, heavier schema |
| `build.ninja` | **O:** 40 MB with ninja escaping; the compile rule is `cc -m64 $ARGS ...`. | Avoid; a parser would reimplement ninja |

Reproducibility (**O**): with paths resolved to absolute and the
source/build roots normalised, the kept flags for 14 TUs are identical
between `qemu-u51/build-default` and the clean scratch tree. The only
dropped-flag difference is `-Werror` (enabled in a git checkout);
`build-pic` differs only by `-fPIC` instead of `-fPIE`. A tree
configured with clang 23.1.7 has identical kept and preprocessing
flags; only its `-W` flags differ.

## Compile classes (build-default, arm-softmmu)

| Class | Entries | Distinct flags |
|---|---|---|
| common (`libqom`, `libqemuutil`, `libhwcore`, `libchardev`, `libmigration`, ...) | 1,775 | none |
| system (`libsystem.a.p`) | 1,222 | `-DCONFIG_SOFTMMU -DCOMPILING_SYSTEM_VS_USER` |
| system_arm (`libsystem_arm.a.p`; `target/arm/*`, `hw/arm/*`) | 161 | `-DCPU_DEFS_H -DTARGET_ARCH_PREFIX=target_arm -DCOMPILING_SYSTEM_VS_USER -DCONFIG_SOFTMMU`, plus `-I{B,S}/target/arm` |
| common_arm (`libcommon_arm.a.p`) | 4 | `-DCPU_DEFS_H -DTARGET_ARCH_PREFIX=target_arm` |
| per-target (`libqemu-arm-softmmu.a.p/target-info-def.c.o`, `qemu-system-arm.p/system_main.c.o`) | 2 | `-DCOMPILING_PER_TARGET -DCONFIG_TARGET="arm-softmmu-config-target.h" -DCONFIG_DEVICES="arm-softmmu-config-devices.h" -DTARGET_ARCH_PREFIX=target_arm` |

The classes conflict: the common class poisons `CONFIG_SOFTMMU`;
`COMPILING_PER_TARGET` and `CPU_DEFS_H` are alternatives; a wrong
class can emit poisoned-identifier clang errors yet still write
byte-identical output with rc=0 (see Risks). Anchor TUs used: `qom/object.c`,
`system/vl.c`, `target/arm/cpu.c`, `target-info-def.c`.

## Extraction and filters

Scratch implementation: `derive_flags.py COMPDB SRCROOT TU...`.

- Use `arguments` if present, else `shlex.split(command)`; expand a
  relative `@file`; drop `argv[0]`. Path values become absolute
  against `directory`.
- Kept with values: `-I`, `-isystem`, `-iquote`, `-idirafter`,
  `-include`, `-imacros`, `-D`, `-U`, `--sysroot`, `-isysroot`,
  `-target`.
- Kept as preprocessing-visible flags: `-std=gnu11`, `-m64`, `-mcx16`,
  `-msse2`, `-O2`, `-fPIE`/`-fPIC`, `-fno-common`,
  `-fstack-protector-strong`, `-pthread`. They set `__OPTIMIZE__`,
  `__PIE__`, `__SSP_STRONG__`, SSE2/cx16 and `_REENTRANT`.
- Dropped: `-o`, `-c`, `-MD`, `-MQ`, `-MF`, the source file, `-g`, all
  `-W*` (including `-Werror`), `-fdiagnostics-color`, `-fwrapv`,
  `-fno-strict-aliasing`, `-ftrivial-auto-var-init`, `-fzero-*`, and
  Meson private `-I` dirs (`*.a.p`, `*.p`). The private dirs hold
  decodetree `.inc` files used only by `.c` files, not headers.
- Duplicates: keep the first occurrence and preserve compiler order.
- Merge per class, not across classes; the defines conflict.

## pxdgen CLI limits

**I:** `scripts/_pxdgen.py:82-105,352-369` accepts only `-I`, `-D`,
`-i` (as `-include`), `-x` and `-P` (also as `-I`). There is no
passthrough. **O** with the patched driver:

| Input | Effect |
|---|---|
| `-pthread` | parsed as `-p thread` (silent) |
| `-fPIE` | parsed as `flags=['PIE']`; unknown `-f` values ignored |
| `-DCONFIG_TARGET="..."` | parsed correctly |
| `-isystem X`, `-iquote X`, `-include X` | read as `-i system` / `-i quote` / `-i nclude`, then fail on the extra positional; a joined `-isystem/x` silently force-includes `system/x` |
| `-std=gnu11`, `-O2`, `-m64`, `-U X` | argparse error |

Two delivery options: keep the `-I`/`-D` mapping (include dirs in
clang's quoted order: `-iquote`, `-I`, `-isystem`, resource dir; all
become `-I`; pxdgen never reads system-header status), or add a
`--clang-arg` passthrough in U8. The passthrough is cleaner; it is a
fork change and must be fixture-pinned.

## Derived flag set (arm-softmmu, system_arm class)

`$S` = source root, `$B` = build root. **O**, from
`prof_sysarm.pxdgen.json`, 112 argv entries:

```text
-I $B -I $S -I $S/include -I $S/host/include/x86_64
-I $S/host/include/generic -I $S/tcg/x86_64 -I $B/target/arm
-I $S/target/arm -I $B/subprojects/dtc/libfdt -I $S/subprojects/dtc/libfdt
-I $B/subprojects/libvduse -I $S/subprojects/libvduse -I $B/qapi -I $B/trace
-I $B/ui -I $B/ui/shader
-I <pkg-config dirs: p11-kit-1, libpng16, pixman-1, glib-2.0, libmount,
    blkid, sysprof-6, gio-unix-2.0, gtk-3.0, pango-1.0, cairo,
    gdk-pixbuf-2.0, glycin-2, at-spi2-atk/2.0, at-spi-2.0, atk-1.0,
    dbus-1.0, fribidi, harfbuzz, freetype2, libusb-1.0,
    /usr/include/x86_64-linux-gnu>
-I $S/linux-headers -I $B/linux-headers -I /usr/include/mit-krb5
-I <toolchain>/lib/clang/23/include              # pxdgen-specific
-D _GNU_SOURCE -D _FILE_OFFSET_BITS=64 -D _LARGEFILE_SOURCE
-D _REENTRANT -D _DEFAULT_SOURCE -D _XOPEN_SOURCE=600
-D NCURSES_WIDECHAR=1 -D CPU_DEFS_H -D TARGET_ARCH_PREFIX=target_arm
-D COMPILING_SYSTEM_VS_USER -D CONFIG_SOFTMMU
-i qemu/osdep.h                                  # convention-derived
pp: -std=gnu11 -m64 -mcx16 -msse2 -O2 -fno-common
    -fstack-protector-strong -pthread -fPIE
```

- `CONFIG_TARGET`/`CONFIG_DEVICES` appear only in the per-target class.
  `system_arm` gets target identity from `TARGET_ARCH_PREFIX` and the
  `target/arm` include dir; `arm-softmmu-config-target.h` defines
  `TARGET_ARM`, `TARGET_LONG_BITS 32`, `TARGET_BIG_ENDIAN 0`, etc.
- The `-I` mapping widens angle-bracket search (`$S/include` has
  `elf.h`); output did not change on the five headers, but a larger
  corpus could differ.

## Forced includes

- The build force-includes nothing: **O**, 0 `-include` flags in the
  compdb.
- `-i qemu/osdep.h` is a QEMU convention
  (`docs/devel/style.rst:291-303`), not a Meson flag. It stays a fixed
  pxdgen input for every header.
- The 2025 `-i` list came from `rust/wrapper.h`, which no longer
  exists. The current six `rust/bindings/*-sys/wrapper.h` files give
  **37 unique includes** (`qemu/osdep.h` appears six times), not 38.
- **O:** the 37-header set is byte-identical on `qom/object`,
  `boards`, `register`, `target/arm/cpu`, `memory`, `typedefs`,
  `qapi/error` and `monitor/monitor`. Only `qemu/main-loop.h` changes:
  it gains `ctypedef struct MemReentrancyGuard: pass` and cimport/C go
  from FAIL to PASS. `-i qemu/mem-reentrancy.h` alone is sufficient.
- `-icpu.h` is not needed: `target/arm/cpu.h` is an input header and
  its own includes resolve from its directory.
- `monitor/monitor.h` still fails with or without the set; it needs
  `-r -w` or F2, not `-i`.

## Generated headers

- **At configure time (O):** `config-host.h`,
  `arm-softmmu-config-target.h`, `arm-softmmu-config-devices.h`,
  `compile_commands.json`, `meson-info/`.
- **Needs ninja (O):** `config-poison.h`, `qapi/` (236 headers),
  `trace/` (147), `hmp-commands*.h`, `qemu-version.h`,
  `qemu-options.def`, `ui/*.inc`, `ui/shader/*.h`.
- Minimal invocation (**O**):
  `ninja -t query libqom.a.p/qom_object.c.o | awk '/\|\|/{print $2}'`
  lists 408 order-only outputs; `ninja $(cat genh.txt)` ran 173 steps
  in 2.1 s and built no `.o` files. `target_arm_cpu.c.o` adds 11
  decodetree `.inc` files; `system_vl.c.o` adds `ui/dbus-display1.h`.
  Neither is needed for headers.
- `config-poison.h` is built from every configured target's config
  headers, so even "target-independent" parses depend on
  `--target-list`.
- The scratch and `qemu-u51` headers are identical except `trace/`
  `#line` paths (build layout).

## Regeneration results

Pinned 23.1.7, fork `246b7af` + working tree (`cursors.py` sha256
`75ef1668...`, diff `575a420e...`), file mode, `-j 1`,
`PYTHONHASHSEED=0`:

| Header | Size | Repeat | Cimport | C | vs U23 |
|---|---|---|---|---|---|
| `qom/object.h` | 14,005 | identical | PASS | PASS | byte-identical |
| `hw/core/boards.h` | 12,017 | identical | FAIL `MachineState.NVDIMMState` (F4) | - | byte-identical |
| `hw/core/register.h` | 3,209 | identical | PASS | PASS | byte-identical |
| `target/arm/cpu.h` | 71,428 | identical | FAIL `unnamed at <abs path>` (F5) | - | identical after path normalisation |
| `system/memory.h` | 21,802 | identical | FAIL `__int128` (F6) | - | byte-identical |

- The mapped `system_arm` profile, the passthrough variant, `system`,
  per-target, `qom` and the clang-configured tree all produce identical
  output on the five headers.
- **O:** under the wrong (`qom`) class, `cpu.h` emits 8 poisoned
  identifier errors and still exits 0 with identical output. A wrong
  class cannot be detected from the output; check diagnostics (F8).
- `boards.h` and `memory.h` print 52 B `Skip in_imports=...` on stdout.

## U9 options

Resolved by D12/D13: option 2 (a Meson `custom_target`), gated behind a
disabled `pxdgen` feature, reading `compile_commands.json` at build
time. The options below are kept as the record. The cross-cutting
question was whether pxdgen (GPLv3, unpackaged) plus pinned libclang
23.1.7 and its bindings become a QEMU build dependency.

1. **Script reading `compile_commands.json` after configure**, calling
   pxdgen outside Meson (or as a `run_target`). Smallest Meson impact;
   nothing new in a default build. Not tracked as a dependency; the
   user re-runs it. Depends on the compdb schema and anchor TUs.
2. **Meson `custom_target`** that generates the pxd tree at build
   time. Regeneration is tracked, with `rust.bindgen` as precedent,
   but a `custom_target` cannot query another target's compile
   arguments; it would read `compile_commands.json`/`intro-targets`
   or rebuild them from dependencies. Needs a configure option and
   `find_program`; a new optional external build-time dependency and
   an upstream `meson.build` change.
3. **Configure-time flags file** (for example
   `pxdgen-<target>-<class>.flags`) consumed by a script. Pinned,
   reviewable, diffable for U7; still needs the upstream Meson change
   unless combined with 1.

## Open decisions for the user

1. ~~**Compile class per pxd tree**~~ — resolved by D12: a per-header
   compile-class manifest.
2. ~~**Flag delivery**~~ — resolved by D12: a repeatable `--clang-arg`.
3. ~~**U9 option**~~ — resolved by D13: option A, a gated
   `custom_target` reading `compile_commands.json` at build time. D12
   supplies the manifest and `--clang-arg`.
4. ~~**The `-r -w` and forced-include choices**~~ — confirmed
   2026-12-07: they remain separate from the Meson-derived flags; they
   are not build-derived. U7/U9 use the explicit `-i qemu/osdep.h`.

## Risks

- pkg-config dirs are host-specific (gtk, sysprof, krb5,
  `/usr/include/x86_64-linux-gnu`); reproducibility needs a host
  record.
- The `-I` mapping widens angle-bracket search.
- argparse traps are silent (`-pthread` -> `-p`, `-f*` ignored, joined
  `-isystem/x` -> forced include). Flags must be translated, never
  passed raw.
- A wrong compile class can produce identical output with rc=0.
- `config-poison.h` depends on `--target-list`; trace headers embed
  the build layout in `#line`.
- The `system_arm` anchor may move in QEMU's single-binary refactor.
- U52 counted 38 forced includes; U53 counts 37 unique. Accepted as
  historical on 2026-12-07: U7/U9 settled the operative set as the
  explicit `-i qemu/osdep.h`; the 2025 count is not reproduced.

## Evidence hygiene

**O:** the U53 probe's `check.sh` rewrote four logs under
`/tmp/opencode/u6b-probe/m_U23/.chk/hw.core.boards/` (`c1.pyx`,
`c2.pyx`, `c1.cy.log`, `c2.cy.log`). They were rebuilt from the same
`boards.pxd`, so they should match the U52 originals, but the original
files are not preserved. No repository file changed. U7 must use its
own scratch root, not the U52 one.

## References

- `.agents/knowledge/patterns/pxdgen-contract.md` — U6 contract.
- `.agents/knowledge/patterns/pxdgen-refactor-plan.md` — U52 recovered
  invocation and refactor stages.
- `.agents/decisions.md` — `qemu:D10`, `qemu:D11`.
- Scratch: `/tmp/opencode/u53-probe/` — `derive_flags.py`,
  `mkprofile.py`, `drive_m.py`, `run.sh`, `check.sh`, `prof_*`.