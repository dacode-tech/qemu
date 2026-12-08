# pxdgen external libraries: set, Meson delivery, glib tree, link set

Store: `qemu:U63` · Epic: E2 · Status: survey and probe 2026-12-09, revised after review 2026-12-09

## When to Use

Read before adding an external-library tree to the pxdgen rule, before
`qemu:U12` (the Cython extension) and whenever the manifest
(`scripts/pxdgen-headers.txt`) gains a header that reaches a new
library. It fills section 11 of
[`pxdgen-contract.md`](pxdgen-contract.md#11-external-libraries-intrinsics-and-system-types).
Evidence is marked **O** (command run, output seen) or **I** (read from
code). Nothing in `meson.build`, `scripts/` or the fork was changed.

## Result

- **Binding (pxd) set:** glib and gmodule, as one target-independent
  tree `pyqemu/glib-2.0`. The production tree is scoped to the headers
  the Cython files actually use (the qemu-old precedent), not every
  header the umbrellas reach; the survey's 80-pxd tree proves the
  recipe. `gmodule.pxd` is always generated; only its **link** follows
  `gmodule.found()`. pixman and libffi get no tree today: the manifest
  headers do not reach them (**O**).
- **Flags:** from the `compile_commands.json` entry of an existing
  class anchor (`common`: `qom/object.c` in `libqom`), the same source
  the U9 rule uses. No pkg-config call, no new configure state.
- **Generation:** pxdgen file mode, one parse per library header, with
  the umbrella context rebuilt by forced includes ("umbrella-prefix
  batch"). 80 pxds, 0 clang errors, repeat byte-identical, 80/80
  cimport and 80/80 C under both `-include glib.h` and the QEMU
  consumer context, 0 declaration-set differences (**O**). The 2025
  directory-mode command is rejected: it silently degrades types (**O**).
- **glib API floor (D16: option a):** the tree declares the host API
  for the used headers, including two names QEMU poisons; QEMU's
  consumer context rejects those and post-2.66 calls at the C boundary
  (**O**). D16 signed 2026-12-09: host-API tree with consumer-side
  enforcement; see [glib API floor](#glib-api-floor-d16-option-a).
- **Layout:** the tree is a Cython include-path root, never a package
  component. `cimport` spells root-relative names (`glib.glist`); the
  hyphen in `glib-2.0` is legal only because of that (**O**).
- **Link set:** the extension takes the target's `arch_deps` (the
  emulator executable's dependency objects), which already contain
  `glib` (+`gmodule` when found), `pixman` and, with TCI, `libffi`. No
  hand list.
  Proven at small scale with a standalone Meson project (**O**).

## Pinned inputs (this probe)

**O**, `run.sh pins` → `out-pins.txt`:

| Input | Value |
|---|---|
| pxdgen fork | `/media/2TB/mouse/qemu/pxdgen`, branch `fixes` @ `0adfa566fd57` ("skip the underlying alias for a child-defined typedef"), 0 tracked changes (untracked `a`, `a.diff` ignored); includes D15/U88 `0086fc7` |
| Toolchain | `/media/2TB/mouse/qemu/toolchains/llvm-23.1.7`, clang 23.1.7 (`6532c21545b7`); bindings `<toolchain>/python/clang/cindex.py` |
| Runner | `/media/2TB/mouse/qemu/toolchains/pxdgen-venv`: Python 3.14.4, Cython 3.3.2, pxdgen 1.1.1 (editable → the fork) |
| QEMU | worktree `qemu-u63` @ `0d1862d130`; the build's source dir is the main checkout at the same commit (`scripts/pxdgen-gen.py` and the manifest identical) |
| Build data | `/media/2TB/mouse/qemu/qemu-u79-build` (read only): arm-softmmu, `-Dpxdgen=enabled -Dplugins=true -Ddocs=disabled`, `modules=disabled`, `tcg_interpreter=false`, `python_bindings=disabled`; Meson 1.12.0, gcc 15.2.0 |
| Host libraries | glib/gmodule 2.88.0, pixman 0.46.4, libffi 3.5.2 (installed, unused by this build) |

The contract's "Pinned inputs" section predates D15 and the
`--clang-arg` passthrough; do not reuse its fork state.

Tracked prototype: [`.agents/tests/pxdgen/u63/`](../../tests/pxdgen/u63/README.md)
— `genext.py` (the recipe below) and `declcheck.py` (the
declaration-set check), with the exact rerun command and expected
output in its README. They import `scripts/pxdgen-gen.py` and do not
modify it.

Probe scratch: `/tmp/opencode/u63-probe/` — `run.sh STAGE...`
(`pins flags closure intro mapi dirmode dirglib umbrella prefix
prefix2 prefix3 declcheck floor mproj neg const`), `cimport_all.sh
TREE FRESH-DIR [glib|osdep]`, `closure.py`, `flags.py`, `pxdargs.py`,
`floor/`, `mproj/`, `neg/`, `const/` and every `out-*.txt`. Generated
trees under `gen/` are evidence only. The stages share `out-*.txt` and
`gen/` and are **not** safe to run concurrently; run them
sequentially. Each `cimport_all.sh` run writes to its own
`mktemp -d chk/...` and refuses a non-empty directory (the earlier
shared `chk/P3` could be corrupted by concurrent runs; it is kept as
`chk.old-shared/` and is not evidence).

## Library set

| Library | Meson object | Selected when | Reached by manifest headers | pxd tree | Linked |
|---|---|---|---|---|---|
| glib-2.0 | `glib_pc` → `glib` (`meson.build:1072,1112`) | always | **yes**: 88 headers under `/usr/include/glib-2.0` + `glibconfig.h` (**O**) | `pyqemu/glib-2.0` | always, via `glib` |
| gmodule | `gmodule` (`meson.build:1075-1083`) | modules → `gmodule-export-2.0`; plugins → `gmodule-no-export-2.0`; else `not_found` | **yes**: `gmodule.h` via `include/qemu/transactions.h:42` (**O**/**I**); its headers ship in the glib dir | `gmodule.pxd` in the glib tree, **always** | only when `gmodule.found()`, via `glib` |
| pixman-1 | `pixman` (`meson.build:1167-1171`) | `have_system` or `have_tools` (or explicit) | **no** (**O**: 0 headers); reached through `include/ui/qemu-pixman.h:10` → `ui/console.h` | none until a manifest header reaches `pixman.h` | yes, system emulators (**O**) |
| libffi | `libffi` (`tcg/meson.build:19-22`) | `-Dtcg_interpreter=true` only | **no**: `include/tcg/helper-info.h:24` under `CONFIG_TCG_INTERPRETER` (**I**); `#undef` here (**O**) | none; **skipped** | only with TCI, via `tcg_ss` |
| gio/gobject, gtk, zlib, gnutls, ... | various | per configure | **no** (**O**) | none | yes, via `arch_deps` (**O**) |
| sysprof-capture | glib's Cflags add `-I/usr/include/sysprof-6` | with glib | **no** (**O**) | none | — |
| libc / system | — | — | 228 system headers (**O**) | Cython `libc.*`, contract choice g | libc |

- **gmodule: tree always, link conditional (user requirement).**
  QEMU includes `<gmodule.h>` unconditionally
  (`include/qemu/transactions.h:42`); the header ships in the same
  package and include directory as `glib.h`, and the three gmodule
  `.pc` variants carry glib's Cflags (**O**, `out-intro.txt`: `dpkg -S`
  → `libgio-2.0-dev` for both files; probe-only queries). Generation
  therefore does not depend on `gmodule.found()`; `libgmodule` is
  linked only when it is found. A binding that calls `g_module_*`
  without it fails loudly at import (**O**, `out-mproj.txt`: the same
  object linked with glib only → `ImportError: ... undefined symbol:
  g_module_supported`). Gating the tree on `gmodule.found()` is
  **rejected**: it contradicts the requirement and buys nothing over
  that loud failure. Always generating breaks nothing (**O**:
  `gmodule.pxd` passes cimport and C in both modes; the stub calls
  `g_module_supported`).
- **libffi:** TCI is not the binding target (arm-softmmu uses the
  native TCG backend). The qemu-old wrapper `cimport`s `ffi` for its own
  dynamic calls (`qemu.pyx:6-7,32-147`); that is a wrapper-layer
  dependency, a new external dependency needing its own decision, not a
  QEMU library.
- **Not copied:** the prototype `system_libs` (`setup.py:40-60`, numa,
  brlapi, capstone, drm, gbm, ...) was a host link list; the link set
  below comes from Meson instead.

### Evidence: reach of the manifest headers

**O**, `run.sh closure` (`closure.py`: each manifest header preprocessed
with `clang -M -include qemu/osdep.h` and its class's compdb flags):

```text
== (system): 228 headers
   ffi/pixman: none
== /usr/include/glib-2.0: 88 headers
   glib-unix.h glib.h glib/deprecated/gallocator.h ... glib/gprintf.h ...
   glib/gstdio.h ... gmodule.h gmodule/gmodule-visibility.h
== /usr/include/x86_64-linux-gnu: 156 headers
== /usr/lib/x86_64-linux-gnu/glib-2.0/include: 1 headers
   glibconfig.h
```

The `system` class anchor's include list does contain
`/usr/include/pixman-1` (**O**, same output): the pixman flags are
available when needed, the headers are just not reached.

**I:** the umbrellas beyond `glib.h` come from QEMU itself:
`include/glib-compat.h:32-35` includes `glib.h`, `glib/gstdio.h`,
`glib-unix.h`; `glib/gprintf.h` is in the closure too.

## Meson delivery

### What a dependency object exposes

**O**, `run.sh intro mapi flags`:

- `meson introspect --dependencies` keys rows by name and keeps one:
  the `glib-2.0` row is `meson_variables=['glib_static']` with
  `libglib-2.0.a` link args, i.e. `tests/migration-stress/meson.build:2`,
  not QEMU's `glib_pc`; the `glib` `declare_dependency` (with
  `GLIB_STATIC_COMPILATION` and gmodule) has no row. **Rejected**.
- A dependency has no string accessor for its flags:
  `glib_pc.get_compile_args()` → `ERROR: Unknown method
  "get_compile_args"`. `get_variable(pkgconfig: 'includedir')` works
  (`/usr/include`, precedent `meson.build:4322`) but only rebuilds
  glib's `.pc` layout by hand, and a `declare_dependency` returns the
  default (`<none>`). A configure-time flags file would therefore copy
  `.pc` knowledge into `meson.build`. **Rejected**.
- `compile_commands.json` exists at configure time and already holds
  the exact flags: `add_project_dependencies(glib.partial_dependency(
  compile_args: true, includes: true))` (`meson.build:1125`) puts glib
  on every QEMU TU. 3210 entries, 2739 carry both glib `-I`; the 471
  without are 468 subproject TUs and 3 under `target/`. The `common`
  anchor yields:

```text
-I /usr/include/glib-2.0   [external]
-I /usr/lib/x86_64-linux-gnu/glib-2.0/include   [external]
-I /usr/include/sysprof-6   [external]
-D ['_GNU_SOURCE', '_FILE_OFFSET_BITS=64', '_LARGEFILE_SOURCE']
pp ['-m64', '-std=gnu11', '-O2', '-mcx16', '-msse2', '-fno-common',
    '-fstack-protector-strong', '-pthread', '-fPIE']
```

### Recommended mechanism

Derive from a known `compile_commands.json` entry, through the
existing class anchors. It is the U9 source (D10/D12/D13), needs no
pkg-config and no new configure output, and the parse sees glib with
the same ABI-relevant defines as QEMU's own TUs.

- **Per library:** an anchor class (`common` for glib/gmodule,
  `system` for pixman, a `tcg/tci.c` class for libffi), the umbrella
  list, the guard define (`__GLIB_H_INSIDE__`), excludes, and the
  condition for generating the tree (glib/gmodule: always; pixman: a
  manifest header reaching it). Link conditions stay on the dependency
  objects (`gmodule.found()`), not on the tree.
- **Roots** (`-P`, and the path that names each pxd): the anchor's
  include dirs outside the source and build roots that the umbrella
  closure touches. **O:** glib → `/usr/include/glib-2.0`,
  `/usr/lib/x86_64-linux-gnu/glib-2.0/include`; `sysprof-6` drops out.
- **Plug-in point:** a library mode in `scripts/pxdgen-gen.py` reusing
  `CompDB.flags`, `split_flags`, `resource_dir`, `collect` and
  `install` (lock + stamp), driven by a separate `custom_target` per
  library, once per build, outside the `foreach target` loop
  (`meson.build:4867`), and added to the `pxdgen` alias. It differs
  from `run_pxdgen()` (`pxdgen-gen.py:218-250`) in: no
  `-i qemu/osdep.h`, no QEMU `-p`/`-P`, umbrella-derived roots and
  forced includes, and an allowed empty result for macro-only headers
  (`collect()` errors today). `genext.py` is the working prototype.
  The per-target QEMU trees do not depend on it (a1: they re-declare
  glib types locally).
- **The extension** gets the same objects for compile and link (next
  sections); ordering is a `declare_dependency(sources: <stamp>)`,
  which Meson turns into an order-only edge on the Cython step.

## Generation recipe

### What the 2025 command does after D15

All **O**; 78 = files under `glib/` (`gprintf.h`/`gstdio.h` included).

| Variant | Command shape | Result |
|---|---|---|
| A1 | 2025 README: dir mode on `glib/`, `-P`/`-w` both roots, `-D__GLIB_H_INSIDE__`, pkg-config → anchor flags | rc=0, 11 s, 78 pxds, **24 clang errors** (`gi18n-lib.h`, `glib-autocleanups.h`, `glib-typeof.h`, `guri.h`, `gversionmacros.h`); 78/78 cimport, 77/78 C |
| A2 | A1 + `-r` | byte-identical to A1 (under D15 `-r` no longer changes the output) |
| B1 | A1 + `-i glib.h` | rc=0, 54-60 s, **50 clang errors**: `#pragma once` main files re-entered (`guri.h`, `gpathbuf.h`, `grcbox.h`), unguarded `glib-autocleanups.h` |
| C1/C2 | file mode on `glib.h`, with/without `-r -w` | rc=0, **0 files**: D15 scope is the main header; `glib.h` declares nothing |
| P3 | umbrella-prefix batch (below) | rc=0, ~9-11 s at `-j 8`, **0 clang errors**, 80 pxds, repeat identical, 80/80 cimport, 80/80 C (`-include glib.h` and the `osdep` consumer mode), declaration-set check 0/0 |

Under D15 each pxd is self-contained (local re-declarations, no
cross-module glib cimports), so directory mode is structurally usable;
the defect is the context. A1 parses each header alone; a header that
is not self-contained loses types **silently** (exit 0):

```text
# gen/A1/glib/guri.pxd
gboolean g_uri_split(gchar*, GUriFlags, ..., gchar**, int**)
GUri* g_uri_parse(gchar*, GUriFlags, int**)
int g_uri_error_quark()
# gen/P3/glib/guri.pxd
gboolean g_uri_split(gchar*, GUriFlags, ..., gchar**, GError**)
GUri* g_uri_parse(gchar*, GUriFlags, GError**)
```

The U9 rule treats any clang error as a failure, so A1 would be
rejected by the build anyway.

### The umbrella-prefix batch (recommended)

For each umbrella U, `clang -H` lists every file U reaches, in
first-inclusion order. Each file H under the library roots (generated
once, in its first umbrella's context) is parsed in pxdgen file mode as
the main file, with the earlier siblings of H and of each of its
ancestors force-included (`-i`), in order. An ancestor is never forced,
so a `#pragma once` main file is not re-entered; a forced file brings
its own subtree, so an unguarded header is not included twice. This
rebuilds the context U gives H **except** any text of H's ancestors
before the `#include` line. Such a gap is not guaranteed to surface: a
lost `#define` that an `#if` in H tests changes the declaration set
silently, so 0 clang errors alone does not prove the tree exact.

**Declaration-set check (O, `run.sh declcheck`, `declcheck.py`):** each
umbrella is parsed once by libclang in its real context; every named
function, typedef, record, enum and extern variable it declares in a
file under the roots must appear in that file's pxd, and every function
a pxd declares must be one the umbrella declares in that file. It
compares names, not types or `#if`-selected signatures.

```text
### declcheck P3
declcheck: 80 pxd files, 2247 expected declarations, 0 missing, 0 unexpected functions
rc=0
### declcheck A1   (control: the check detects loss)
glib_unix.pxd: missing ['GUnixFDSourceFunc', 'GUnixPipe', ...]
glibconfig.pxd: missing ['GPid', 'gint16', ...]
gmodule.pxd: missing ['GModule', ...]
declcheck: 81 pxd files, 2247 expected declarations, 53 missing, 2 unexpected functions
rc=1
```

For glib 2.88 the per-header parses therefore declare exactly the
names the umbrella parse declares; a type-level comparison is not
done.

Command per header (**O**, from `out-P3.txt`, `$G=/usr/include/glib-2.0`,
`$GC=/usr/lib/x86_64-linux-gnu/glib-2.0/include`):

```text
pxdgen -L <toolchain>/lib -x c -j 1 -p $G -P $G -P $GC
  <anchor -iquote/-I/-isystem dirs as -I, in order> -I <toolchain>/lib/clang/23/include
  -D _GNU_SOURCE -D _FILE_OFFSET_BITS=64 -D _LARGEFILE_SOURCE -D __GLIB_H_INSIDE__
  -i <earlier siblings, e.g. glib/galloca.h -i glib/gtypes.h ...>
  --clang-arg=-m64 ... --clang-arg=-fPIE  -o <stage>/<n> <header>
```

Driver (tracked, `.agents/tests/pxdgen/u63/genext.py`; rerun command in
its README): `genext.py --umbrella glib.h --umbrella glib/gstdio.h
--umbrella glib/gprintf.h --umbrella glib-unix.h --umbrella gmodule.h
--define __GLIB_H_INSIDE__ --exclude glib/glib-autocleanups.h`.

- **Exclude** `glib/glib-autocleanups.h`: no include guard, valid only
  inside `glib.h`; its pxd's `#include` re-enters it and fails
  (**O**, P2: `#error "Only <glib.h> can be included directly."`). It
  holds static-inline autoptr helpers Cython cannot use.
- **Empty by design** (macro-only, 0 files, 0 errors): `glib.h`,
  `galloca.h`, `gmacros.h`, `gversionmacros.h`, `glib-visibility.h`,
  `glib-typeof.h`, `deprecated/gmain.h`, `gmodule/gmodule-visibility.h`.
- **Output tree (O):** 80 pxds, 4527 lines, no absolute paths; stamp
  sha256 `c80b52e1...` identical on two runs:

```text
pyqemu/glib-2.0/
  glibconfig.pxd  glib_unix.pxd  gmodule.pxd
  glib/garray.pxd ... glib/gtypes.pxd ... glib/gvariant.pxd   (72)
  glib/deprecated/{gallocator,gcache,gcompletion,grel,gthread}.pxd
```

  No `__init__.pxd`: Cython 3.3.2 resolves `glib.glist` without it.
  Hyphens become underscores in file names (`glib-unix.h` →
  `glib_unix.pxd`, `extern from "glib-unix.h"`).

## Layout and include path

**O**, `run.sh mproj neg` (`out-mproj.txt`, `out-neg.txt`):

| Check | Result |
|---|---|
| `from pyqemu.glib-2.0.glib.glist cimport GList` | `Expected 'import' or 'cimport'`, rc=1 |
| `from glib.glist cimport GList`, no include path | `'glib/glist.pxd' not found`, rc=1 |
| same with `-I <build>/pyqemu/glib-2.0` | rc=0 |
| Cython C output compiled without `-include glib.h` | `glib/gtypes.h:31:2: error: #error "Only <glib.h> can be included directly."` |
| same with `-include glib.h` | rc=0 |
| QEMU tree `hw.core.qdev` `DeviceState.unplug_blockers` (a1 `GSList`) passed to `glib.gslist.g_slist_length` | cython rc=0; `cc -fsyntax-only -include qemu/osdep.h` + common flags rc=0 |
| Python-level import of `glib` in the generated C | none (only `#include "glib/..."`): the tree is cimport-only |

- `glib-2.0` is an include-path root, so the hyphen never appears in a
  module name. The mechanism is Cython's include path: `cython -I DIR`
  (Meson `cython_args: ['-I', DIR]`), or `include_path=` in
  `cythonize()`. Each tree (glib and per-target QEMU) is its own root;
  their top-level names do not collide (`glib`, `glibconfig`,
  `glib_unix`, `gmodule` vs `qom`, `qemu`, `hw`, ...).
- The extern spelling is the member header (`glib/glist.h`), which glib
  forbids including first. The extension must include the umbrella
  first; the existing contract rule `-include qemu/osdep.h` (contract
  section 2) does that, since `osdep.h` → `glib-compat.h` → `glib.h`.
  A glib-only module uses `-include glib.h`.

## glib API floor (D16: option a)

QEMU compiles against a glib API floor that the tree does not encode.
**O**, `run.sh floor` → `out-floor.txt`:

```text
include/glib-compat.h:22:#define GLIB_VERSION_MIN_REQUIRED GLIB_VERSION_2_66
include/glib-compat.h:27:#define GLIB_VERSION_MAX_ALLOWED GLIB_VERSION_2_66
include/glib-compat.h:45:#pragma GCC poison g_slist_sort g_list_sort
gen/P3/glib/glist.pxd:46:    GList* g_list_sort(GList*, GCompareFunc)
gen/P3/glib/gslist.pxd:42:    GSList* g_slist_sort(GSList*, GCompareFunc)
post-2.66 availability markers in the covered headers: 308
```

The tree is parsed with the anchor's command-line flags only, so it
sees the host 2.88 API. `glib-compat.h` enters through `qemu/osdep.h`,
which is a convention rather than a flag (`pxdgen-meson-flags.md`,
"Forced includes"). The consumer probes use the full `qom/object.c`
compile flags of the u79 build, including `-Werror` (`werror=true`),
with `-include qemu/osdep.h`, as the U12 extension will (contract
section 2):

| Probe | Result |
|---|---|
| C `floor.c`: `g_list_sort(...)` | `error: attempt to use poisoned 'g_list_sort'` (an error even without `-Werror`) |
| C `floor.c`: `g_strv_builder_new()` (2.68) | `error: 'g_strv_builder_new' is deprecated: Not available before 2.68 [-Werror=deprecated-declarations]`; a warning without `-Werror` |
| C `floor_ok.c`: `g_list_sort_with_data` (control) | rc=0 |
| C `floor.c` with `-include glib.h` only | rc=0 (no floor without QEMU's compat header) |
| Cython `poison.pyx` cimports and calls `g_list_sort` | cython rc=0; C `poison.c:2148: error: attempt to use poisoned 'g_list_sort'` |
| Cython `postfloor.pyx` calls `g_strv_builder_new` | cython rc=0; C `-Werror=deprecated-declarations` error |
| Cython `unused.pyx` cimports `glib.glist`/`glib.gslist`, calls only `*_length` | rc=0 |
| `cimport_all.sh gen/P3 <fresh> osdep`: every module, same flags | 80/80 cimport, 80/80 C |

Cython emits no prototype for an extern function and only names one
where it is called. A declared but unused poisoned or post-floor name
is therefore harmless, and the failure is a C compile error at the
call site, not a silent ABI problem.

**Consumer rule (holds under every option):** every C compile of
generated output includes `qemu/osdep.h` first (contract section 2),
and the hand-written wrapper layer must not call or re-export poisoned
or post-floor names.

Options:

- **(a) Host-API tree, consumer-side enforcement.** This is the status
  quo and needs no generator filter. The floor is enforced by the C
  compiler at the call site (**O** above). The tree misrepresents what
  is callable, and a misuse is caught only when the wrapper is built.
- **(b) Floor-filtered tree.** Parse with the floor applied, then drop
  the poisoned names and every declaration marked unavailable before
  2.66. The tree then matches QEMU's view. Doing this needs new
  generator or `genext` logic. The availability marking becomes a
  `deprecated` attribute only when the parse defines the floor macros
  (**I**, `glib/glib-visibility.h:32`: `GLIB_UNAVAILABLE` →
  `G_UNAVAILABLE`), and the poison pragma is not a declaration
  attribute at all. It also
  needs fixtures, and it couples the tree to QEMU's compat header.
- **(c) Hybrid.** Keep the full tree and add an allowed-API manifest or
  a separately filtered view that the wrapper layer cimports. This is
  more machinery, and only worth it if both views have consumers.

Chosen: **(a)** (D16, 2026-12-09). The failure is loud and at compile
time, `osdep.h` is already mandatory, and no generator change is
needed; revisit (b) if wrapper authors keep hitting the floor. The
external-library tree is scoped to the headers the Cython files
actually use, so the floor only covers the used subset. The probe does
not change the generator or the recipe.

## Extension compile and link

**O**, standalone Meson project `mproj/` (not QEMU's `meson.build`): the
QEMU `glib`/`gmodule` objects reproduced, a non-default `anchor.c`
static library as the class anchor, `genext.py` as a `custom_target`
writing `<build>/pyqemu/glib-2.0`, and
`py.extension_module('stub', 'stub.pyx', dependencies: [glib,
declare_dependency(sources: pxd_glib)], c_args: ['-include', 'glib.h'],
cython_args: ['-I', glib_root])`:

```text
anchor entry before any build: libanchor.a.p/anchor.c.o ... -I/usr/include/glib-2.0
  -I/usr/lib/x86_64-linux-gnu/glib-2.0/include -I/usr/include/sysprof-6 ...
build.ninja: build stub...so.p/stub.pyx.c: cython_COMPILER .../stub.pyx || pxd-glib-2.0.sha256
[2/4] cython -M --fast-fail -3 -I .../build/pyqemu/glib-2.0 .../stub.pyx ...
[4/4] cc -o stub...so ... -Wl,--start-group /usr/lib/x86_64-linux-gnu/libglib-2.0.so
      /usr/lib/x86_64-linux-gnu/libgmodule-2.0.so -Wl,--end-group -pthread
NEEDED libglib-2.0.so.0, libgmodule-2.0.so.0, libc.so.6
python: list 5 keys 7 sizes (8, 8, 4) gmodule True
```

The stub cimports from `glib.gtypes`, `glib.glist`, `glib.ghash`,
`glibconfig` and `gmodule`, and passes `ghash`'s re-declared `GList*`
to `glist`'s `g_list_length` (a1 identity, works). Cython's depfile
lists the cimported pxds, so a changed tree rebuilds the extension.

**Link set for the real extension (I, plus O for the list):** the
extension embeds the target's QEMU objects (U51 `qemu_libs`,
`meson.build:4636-4649`), so it needs their external dependencies. Meson
already has them as `arch_deps` (`meson.build:4398-4512`), which
`qemu-system-<target>` links with `exe['dependencies']`
(`meson.build:4592-4599`). The extension should use
`arch_deps + [target_stubs]` plus `python.dependency()` (QEMU's
`python` installation object, `meson.build:85`; which interpreter the
extension targets is a U12 question) and the pxd-order dependencies. For this build that is (**O**, `out-intro.txt`, from the
`qemu-system-arm` link line): zlib, gnutls, libpng16, **pixman-1**,
epoxy, gio/gobject/**glib**, zstd, udev, seccomp, ncursesw/tinfo,
**gmodule**, gtk-3 stack (gdk, pango, cairo, gdk_pixbuf, atk,
harfbuzz, X11), libusb, curl, bz2, util, asound, pulse, m, `-pthread`.
libffi joins only with TCI. Including the GUI stack is QEMU's choice
for this configuration, not ours to trim.

## Defects and risks

- **Forced-include reconstruction** (recipe): text in an ancestor
  before its `#include` is lost, possibly silently. For glib 2.88 the
  declaration-set check finds 0 name differences; types and
  `#if`-selected signatures are not compared. Clang errors fail the
  run; the cleaner fix is a generator option (follow-up 5a).
- **glib API floor:** the host-API tree declares poisoned and post-2.66
  names; D16 (option a) keeps that tree and enforces the floor in the
  consumer context; see [the signed rule](#glib-api-floor-d16-option-a).
- **Silent wrong types** in A1-style standalone parses (`int**` for
  `GError**`), exit 0. Any route without a clang-error gate is unsafe.
- **Umbrella-only headers:** generated pxds name `glib/<member>.h`; a
  consumer that does not include `glib.h` first fails in C (**O**).
- **const dropped** on a typedef'd pointee (fork defect, not
  glib-specific): `const gchar *` → `gchar*`, `const gint *` → `gint*`,
  while `const char *` is kept (**O**, `out-const.txt`). Cython then
  accepts writes through such pointers; it does accept `const char*`
  arguments (rc=0).
- **Host-specific:** the tree follows the host glib (2.88 here) and its
  paths; it is generated per build, never checked in (D2/D13).
- **`meson introspect --dependencies`** misreports same-name
  dependencies; do not use it for flags or link sets.
- **Identity across trees:** tested only for `GSList` (QEMU tree vs
  glib tree) at Cython + C-syntax level. The QEMU tree used was the
  u79 `pxd/arm-softmmu` generated 2026-12-08 22:55, after `0adfa56`
  (**I**, by timestamp).
- **Placement mismatch:** U9 writes per-target trees to
  `<build>/pxd/<target>`, not under `pyqemu/`. Cimport names are
  root-relative, so this is a path change only.
- **Cost:** the survey parsed 88 headers (~9-11 s at `-j 8`); the
  consumer-scoped production tree parses fewer (`build_always_stale`).
- **Not proven in QEMU:** the Meson proof is a standalone project; the
  QEMU wiring and the full extension link (U12) are untested.

## Follow-up implementation (proposed, not in the store)

1. **Library mode in `scripts/pxdgen-gen.py`:** `--umbrella`,
   `--header` (the consumer-used member headers; the output filter),
   `--define`, `--exclude`, the anchor class, root derivation from the
   anchor's external include dirs, allowed empty outputs, same lock and
   stamp. Fixture: the consumer subset's file list, 0 clang errors, a
   repeat-identical stamp, a case pinning the `glib-autocleanups.h`
   exclusion and the header filter, and `declcheck.py` as a gate
   (0 missing, 0 unexpected); consider a type-level comparison too.
2. **`meson.build`:** a library spec dict beside `pxdgen_classes`; one
   `custom_target('pxdgen-glib-2.0')` writing
   `<build>/pyqemu/glib-2.0` with the consumer-used header list (the
   survey's five umbrellas prove the context; gmodule always, only its
   link follows `gmodule.found()`), joined to the `pxdgen` alias;
   gated like U9.
3. **U12 extension:** per system target,
   `dependencies: arch_deps + [target_stubs, python.dependency(),
   declare_dependency(sources: [glib stamp, target stamp])]`, the U51
   archives whole-archive, `c_args: ['-include', 'qemu/osdep.h']`,
   `cython_args: ['-I', <glib root>, '-I', <target root>]`. Keep
   `arch_deps` per target (a dict) to reach it outside the loop. D16
   (option a) is signed: compile with `qemu/osdep.h` and keep the
   wrapper off poisoned/post-2.66 names.
4. **Placement:** move the U9 per-target output under `pyqemu/`
   (choice f) so both roots sit in one package directory.
5. **Generator (optional, fork):** (a) a scope-header option, so one
   umbrella parse emits every member file (replaces the forced-include
   rebuild and its gap); (b) an extern-spelling override so members
   name `glib.h`; (c) keep `const` on typedef'd pointees.
6. **Triggers:** add a pixman tree (umbrella `pixman.h`, class
   `system`) when a manifest header reaches `pixman.h`; a libffi tree
   only if TCI becomes a binding target; the wrapper's own libffi use
   (as in qemu-old) needs a separate dependency decision.

## References

- [`pxdgen-contract.md`](pxdgen-contract.md) — sections 2, 10, 11;
  choices a, f, g.
- [`pxdgen-meson-flags.md`](pxdgen-meson-flags.md) — U53 flag source
  and compile classes.
- [`pxdgen-meson-integration.md`](pxdgen-meson-integration.md) — U9.
- [`pxdgen-analysis.md`](pxdgen-analysis.md) — toolchain install.
- [`pyqemu-prototype.md`](pyqemu-prototype.md) — qemu-old trees.
- `/media/2TB/mouse/qemu/qemu-old/python/pyqemu/README.md` lines
  72-90, `setup.py`, `qemu.pyx` — the 2025 reference, not canonical.
