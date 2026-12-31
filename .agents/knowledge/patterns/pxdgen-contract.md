# pxdgen output contract

Store: `qemu:U6` · Epic: E2 · Status: agreed 2026-12-07 (a1, b superseded by D14/U83, f, g); D10/D11/D14/D24 signed · 2026-12-09

## When to Use

Read before `qemu:U7` (regression fixtures), `qemu:U8` (generator
fixes), or `qemu:U12` (Cython integration). This note is the acceptance
criterion those tasks are judged against. It is a local design record;
QEMU policy in `AGENTS.md` and `docs/devel/llm-usage.rst` stays
authoritative.

## Status and authority

- `qemu:D2` is signed: the modified fork remains an external
  GPL-3.0-or-later tool; generated `.pxd` files are build artifacts;
  no pxdgen code is vendored into QEMU.
- `qemu:D10` and `qemu:D11` were signed 2026-12-06: target clang
  23.1.7, no hand edits, Meson-derived per-target flags, iterative
  declaration collection; the generated pxd stays raw and the
  hand-written wrappers own lifetime and errors. See
  `.agents/decisions.md`.
- The user settled the open choices on 2026-12-07: a1 (local opaque
  re-declarations), b2 (numeric `-f defines`, drop and report the
  rest), f (package prefix `pyqemu`, per-target subtree, gated
  build-time generation, accept per-target trees) and g (the
  recommendations below, plus external libraries and system types).
  The section keeps the alternatives and their evidence.
- Evidence is marked **O** (a command was run and the output seen) or
  **I** (read from code). The probe scratch areas are
  `/tmp/opencode/u6-probe/` and `/tmp/opencode/u6b-probe/`; they are
  evidence, not deliverables.

## Layer scope

- The generated `.pxd` tree is the **low-level** Cython layer:
  `cdef extern` declarations for QEMU types and functions. It is not
  the user-facing API.
- Hand-written `.pyx`/`.py` classes and the QEMU initialization
  sequence sit above it (E4, `qemu:U16`-`U20`). The generated layer
  must expose the raw init functions and types those wrappers call; it
  must not hide the lifetime or error rules the wrappers need.
- This contract governs the generated layer only. The class API is a
  separate design.

## Pinned inputs

A `.pxd` is reproducible only against a pinned generator state,
toolchain, QEMU revision and flag list.

| Input | Pinned value |
|---|---|
| Generator | `/media/2TB/mouse/qemu/pxdgen` @ `246b7af` **plus** the uncommitted `src/pxdgen/cursors.py:121` edit (disables the `# F:` debug `yield`) |
| Toolchain | LLVM/libclang 23.1.7 at `/media/2TB/mouse/qemu/toolchains/llvm-23.1.7`; matching Python bindings from the same tag |
| Runner | `/media/2TB/mouse/qemu/toolchains/pxdgen-venv`: Python 3.14.4, Cython 3.3.2, `fork` start method |
| QEMU | `pyqemu` @ `4064636418`; `include/` identical in the `qemu-u51` build tree |
| Build data | `qemu-u51/build-default` (arm-softmmu) for `config-host.h`, `qapi/`, `trace/` |
| Flags | Meson-derived include paths and defines from `compile_commands.json` (D10, U53); the `-r`/`-w`/`-i` context is separate |

The canonical probe invocation is `/tmp/opencode/u6-probe/run.sh`:

```sh
cd /tmp/opencode/u6-probe
PYTHONHASHSEED=0 PYTHONDONTWRITEBYTECODE=1 \
  <venv>/bin/python drive.py -L <toolchain>/lib -x c -j 1 \
  -p $Q/include -P $Q/include -P $Q -P $B \
  -I <toolchain>/lib/clang/23/include -I $B -I $B/qapi -I $B/trace \
  -I $Q -I $Q/host/include/x86_64 -I $Q/host/include/generic \
  -I $Q/linux-headers -I /usr/include/glib-2.0 \
  -I /usr/lib/x86_64-linux-gnu/glib-2.0/include \
  -I /usr/include/pixman-1 -D _GNU_SOURCE -D _FILE_OFFSET_BITS=64 \
  -D _LARGEFILE_SOURCE -D CONFIG_SOFTMMU \
  -D COMPILING_SYSTEM_VS_USER -i qemu/osdep.h -o OUT <absolute header>
```

`drive.py` sets `multiprocessing.set_start_method('fork', force=True)`,
puts the 23.1.7 bindings and the fork's `src`/`scripts` on `sys.path`,
and calls `_pxdgen.main()`; the fork has no `__main__`.

### Profiles

D10 fixes the target and the flag source: LLVM/clang 23.1.7 only, and
the include paths/defines come from Meson's `compile_commands.json`
(written at configure time; no build needed). U53 shows five compile
classes per target, so "the per-target flags" is not one set; the
class per tree is part of open choice f. The derived set is
byte-identical to the minimal U6 profile; the recovered 2025
differences come from `-r -w`, the forced `-i` set and
`COMPILING_PER_TARGET`, not build flags. The two profiles below are
historical comparison inputs.

- **Minimal (U6):** the `run.sh` above. Clang resource dir explicit;
  `-i qemu/osdep.h`; `-D CONFIG_SOFTMMU`; no `-r`, no `-w`.
- **Recovered 2025 (`gen.sh`):** `-r -w` on `include`, build and
  trace; the union of the current `rust/bindings/*-sys/wrapper.h` `-i`
  set (38 headers); `-ipthread.h`; `-icpu.h`; `COMPILING_PER_TARGET`
  and the target `CONFIG_*` defines. It reproduces the 2025 qemu-old
  tree; it makes every pxd target-specific.

The toolchain is part of the semantics, not just the spelling:
libclang 23 returns the forward declaration as the canonical
underlying type for `typedef struct S S; struct S { ... }`, where 21
returns the definition. The 2025 tree used libclang 18.1.3 and PyPI
clang 17.0.6 bindings. See the U52 note.

## Empirical basis

The heavy probe ran the fork on 20 current QEMU headers in file mode and
directory mode, then compiled the generated pxds with the pinned Cython
and with `gcc -fsyntax-only` (no link, no runtime).

- **O:** `include/qom/object.h` -> 14,005 B; `include/hw/core/register.h`
  -> 3,209 B; both rc=0, empty stdout.
- **O:** a 20-header batch produced 19 pxds; `registerfields.h` is
  macro-only and writes no file without `-f defines`.
- **O:** two runs with the same inputs are byte-identical. File mode
  and directory mode differ, and per-file output depends on the batch
  (`_pxdgen.py:139`); directory mode `-j 8` is stable on repeat.
- **O:** the U50 smoke test saw 0 B with a relative header path, but
  the recovered profile does **not** reproduce it (`_pxdgen.py:132`
  applies `abspath`; a path relative to the QEMU root produced full
  output). Keep path resolution explicit and a fixture; do not state
  "0 B" as a current defect. A missing clang resource dir still writes
  a pxd (13,163 B) with wrong types (`int` for `size_t`, `int` for
  `bool`) and rc=0.
- **O:** the consumer probe `p_cons2` (QOM root/unref, `object_new_with_props`
  with `&err` and a NULL sentinel, `error_get_pretty`/`error_free`,
  `object_class_get_list`) passes Cython and C. It needs no generated
  header beyond `qom/object.h`, `qemu/typedefs.h` and `qapi/error.h`.
- **O:** `Object`, `ObjectClass` and `Property` fields are unusable on
  libclang 23: the same file emits a leading opaque
  `ctypedef struct Object: pass` (`object.pxd:12`) before the full
  definition (`object.pxd:81`), and Cython binds the first. This is a
  libclang >= 22 TagType change: `utt.get_declaration()` returns the
  forward declaration where 21 returns the definition. Fix with
  `get_definition()` (U52 F1). `qdev-properties.pxd` has the same
  shape.
- **O:** cross-module same-name structs are accepted by Cython 3.3.2:
  `hr.Object*` and `qo.Object*` interchange, and `qemu.typedefs.Object*`
  equals `qom.object.Object*` in a call. This corrects the inferred
  "distinct types" consequence at `pxdgen-analysis.md:233`.
- **O:** the variadic `...` survives `G_GNUC_NULL_TERMINATED` but is
  lost when the trailing attribute has parentheses
  (`G_GNUC_PRINTF(1, 2)`). `pxdgen-analysis.md:219` is too broad.
- **O:** `PREDEFINEDSUGAR`/`__size_t` was not reproduced:
  `__SIZE_TYPE__` maps to `unsigned long`.
- **O:** unconditional stdout on some headers (`boards.h`, `memory.h`,
  `cpu.h` emit `Skip in_imports=...`), which lands inside the pxd when
  `-o` is omitted.
- **O:** fatal clang diagnostics do not fail the run. The affected pxd
  is written and rc stays 0.
- **O:** `target/arm/cpu.h` emits `ctypedef struct struct (unnamed at
  /media/2TB/.../cpu.h:775:5)`, leaking an absolute host path and
  failing Cython with a syntax error.
- **O:** under the minimal profile, `hw/core/boards.h`,
  `hw/core/cpu.h`, `hw/core/qdev.h`, `hw/core/sysbus.h`,
  `system/memory.h`, `qemu/main-loop.h` and `monitor/monitor.h` do not
  cimport cleanly. Under the recovered profile `qemu/main-loop.h` and
  `monitor/monitor.h` pass; `boards.h`, `target/arm/cpu.h` and
  `memory.h` still fail (`ram_addr_t`/`hwaddr`, anonymous-record
  spelling, `__int128`). The full matrix is in the U52 note.
- **O:** macro output with `-f defines` is only usable for integers,
  hex and floats. Strings and expressions become `const int` with no
  value; function-like macros become `const int F(...)`; the C compile
  fails when a string macro is used. Unknown `-f` values are ignored
  silently. (Pre-b2 evidence. `qemu:U70`/`U74` emitted only numeric
  literals; since D14, `qemu:U83`, forks `79e0363`/`8d6a784`, every
  object-like constant macro is a typed declaration without a value,
  see b below.)
- **O:** two parallel runs into one `-o` crash with `FileExistsError`
  (TOCTOU at `_pxdgen.py:76-77` and `:300-301`).

### Recovered 2025 profile (U52)

- **O:** the operative command was `python/pyqemu/gen.sh`, not the
  stale `README.md` copy; it used `-r -w`, the `rust/wrapper.h` `-i`
  set and `-icpu.h`, with libclang 18.1.3 and the 17.0.6 bindings.
- **O:** exactly one generated file was hand-edited:
  `qemu/hw/boards.pxd`, with two hunks — the missing `ram_addr_t` and
  `hwaddr` scalar typedefs, and the dotted `MachineState.NVDIMMState`
  tag. Both are generator defects and both are reproduced by the
  recovered profile; `README.md:113-114` names exactly them.
- **O:** the recovered profile clears the `main-loop.h` and
  `monitor/monitor.h` cimport failures; `boards.h` and
  `target/arm/cpu.h` persist; `memory.h` changes failure class.
- **I:** the scalar-typedef drop is the gap at `cursors.py:1252-1273`
  and `:1169-1175`; the dotted tag is `utils.py:366-409`.
- The 2025 tree is not canonical. Its two edits are the first U7
  expected-failure cases and the first U8 regression proof.

## Contract

The generated tree must satisfy the following. "Met" means the current
fork satisfies it on the probes; "violated" means it is a U8 fix or a
decision in the next section. This list, not the current output, is the
acceptance criterion.

### 1. File set and paths

- One `.pxd` per header that declares something; no file for a header
  with no declarations, or an explicitly documented empty file.
- The output path mirrors the header path relative to the best `-p`/`-P`
  root: `.h` -> `.pxd`, `-` -> `_` across the whole relative path.
- The output contains no absolute host path, in an include string, a
  type name or a comment. **Violated** (the `# F:` line at HEAD also
  leaks paths and hash seeds). The `unnamed at <path>` spelling of
  `target/arm/cpu.h:775` (`struct {} end_reset_fields;`) is closed
  (`qemu:U146`, fork `304dd32`): see section 4.
- Path resolution must be explicit and reproducible: the header path,
  the `-p`/`-P` roots and the cwd are recorded, and a relative input
  must either resolve deterministically or be rejected with a
  diagnostic. The 0 B case from U50 did not reproduce under the
  recovered profile; keep a fixture. **Open until pinned.**

### 2. Include strings

- `cdef extern from "<rel path>"` uses the QEMU include spelling
  (`qom/object.h`), not an absolute path or a build path. **Met.**
- The pxd does not express the `qemu/osdep.h` prerequisite. The build
  rule is: every C compile of generated output uses
  `-include qemu/osdep.h`. **Documented requirement.**

### 3. Type identity and declarations

- A C type is one Cython type across the tree. A pointer to it is
  usable wherever the header is cimported, and its fields are visible
  in its defining module. **Violated** on libclang >= 22 (the
  opaque-first self-shadow; 21 passes). The cause is the TagType
  canonical-declaration change, not the forward-declaration style;
  fix with `get_definition()`.
- An elaborated `struct X *` reference must resolve to a declared `X`;
  it must not become `Outer.X` or be dropped. **Violated.**
- A forwarded pointer or function typedef must keep the types it
  names. The current generator drops them (`qemu_irq`,
  `ObjectPropertyAccessor`, `GSourceFunc`); the U7 `s13` fixture
  reproduces it. **Violated** (N1).
- `typedef struct X X` yields a forward declaration plus a usable
  definition; `typedef` of an anonymous struct, union or enum must be
  valid Cython and valid C. A union or enum with no tag, named by a
  typedef (`typedef union { ... } U;`, `typedef enum { ... } E;`), is
  declared `ctypedef union U:` / `ctypedef enum E:`, which Cython
  spells `U`/`E` in C, as an anonymous struct behind a typedef already
  was (`ctypedef struct ST:`). A tagged union or enum, with or without
  a same-name typedef (`union TaggedU`, `typedef union U { ... } U;`),
  keeps `cdef union X:` / `cdef enum X:`, spelled `union X`/`enum X`.
  The test is on the cursor, not the `typedef` keyword argument: the
  USR marks a tag named by its typedef `UA`/`EA`
  (`utils.is_typedef_named_anon`). The guard is C-only; C++ still has
  the same defect for this shape (`qemu:U174`). **Met** for C
  (`qemu:U160`, fork `38ebb6a`; fork test `test_anon_typedef`:
  `U`, `E` and `UT` by value as a field, an extern variable, a
  parameter and a result Cythonize and pass gcc; 17 header lines in 9
  U7 goldens have the shape, such as `ObjectPropertyLinkFlags`,
  `run_on_cpu_data` and `BusChildHead`; before, `cdef union U:` emitted
  `union U` and gcc failed with `parameter has incomplete type`).
- A C struct tag is a C type name only through a same-name typedef. A
  tag that no `typedef struct X X;` of the translation unit names
  (before or after the definition) is declared `struct X:` inside
  `cdef extern from`, defined or forwarded, which Cython spells
  `struct X` in C; a tag with a same-name typedef stays `ctypedef
  struct X:`, spelled `X`. A C++ struct names its own type and keeps
  `ctypedef`, unless it is a `cppclass` (`qemu:D32`, below). Cython
  3.3.2 accepts the two forms of one tag from two
  modules for the same pointer, so a1 holds when a typedef is visible
  in one translation unit and not in another. **Met** (`qemu:U92`,
  fork `a433a72`; U7 `s28_bare_struct`; production
  `struct ClockPortInitElem` in `include/hw/core/qdev-clock.h`, named
  only by an array typedef; before, every struct was `ctypedef` and a
  stub naming it failed gcc with `'ClockPortInitElem' undeclared`).
- A constant-array run is spelled outermost dimension first, as C
  declares it: `int g[2][3]` is `int g[2][3]`, not `g[3][2]`, and
  `typedef int t[2][3][4]` is `int[2][3][4]`. The pointer/array
  interleaving around a run is unchanged, and the D31 `__typeof__`
  member path still strips one `[0]` per level. **Met** (`qemu:U165`,
  fork `b39f28e`; fork test `test_array_dims`; no U7 golden has a 2-D
  array).
- Type qualifiers are kept in Cython-parseable spellings: a pointer's
  own const/volatile (`int* const`, `void (*const f)(int)`), a
  record/typedef pointee or array element (`const S*`, `volatile
  S[3]`, `const gchar *` -> `const gchar*`, `qemu:U98`), and
  `convert_dialect` no longer strips `volatile`. A parameter's own
  top-level `volatile` is not part of the function type (C11 6.7.6.3)
  and is dropped. A pointer to an array nests as C writes it (`int
  (*p)[3]`, not `int[3]*`). A volatile-qualified pointer (`int
  *volatile`, `void (*volatile)(int)`, a typedef of one) has no Cython
  declarator spelling: it is emitted live through a generated
  module-level helper ctypedef (`ctypedef int* pxdgen_volatile_ptr_0`,
  first-use order, name collision checked) and declared `volatile
  pxdgen_volatile_ptr_0`, with a stderr warning `[PxdGen] warning:
  volatile-qualified pointer type ... declared as 'volatile
  pxdgen_volatile_ptr_0' through a helper ctypedef in ...` once per
  helper per written header (user decision 2026-12-16: map, do not
  reject). A volatile pointer to an anonymous record uses the D31
  cname and a helper inside a named record; at file scope the record
  has no C name, so the pointer stays live without `volatile` in
  Cython and a `volatile qualifier dropped` warning is printed once
  per dropped type. Only live declarations create helpers or warnings;
  comment-only extern blocks get `pass`. **Met** (`qemu:U200`, fork
  `7805b22`; fork test `test_fnptr_variadic_qualifiers`; U7 goldens
  add const and `...` in 18 fixtures, s08 F9 closed).
- Tagged enums and unions, function-pointer typedefs, function-pointer
  fields and parameters render correctly. **Met** on the probes.
- Parameter names may be dropped; this is acceptable for `cdef extern`.
  **Met.**
- `va_list` as an opaque pointer typedef chain is acceptable, but the
  contract must say so. **Met** (documented).
- A C++ template parameter (type, non-type or template-template) is
  declared by its template's parameter list and never forward-declared
  at namespace scope: a field `T& t`, a member-template constructor
  `A[U](U)`, a template-template reference `C<int>` and a function
  template `V f(V)` render `cppclass A[T]`, `A[U](U)` and `f[V](V)`,
  not a `Forward_Decl 1.5`, and a class template no longer aborts
  rendering. A class-template member typedef (`typedef T value_type`,
  `using alias = T*`) keeps its record scope: it is declared in the
  `cppclass` and named `X.value_type`, never as a namespace-scope
  `ctypedef T ...` where the parameter is not declared. A
  template-template parameter is listed by name (`cppclass B[C]`);
  Cython cannot specialise it (`C[int]` crashes the compiler), so a
  member naming `C<int>` is commented unsupported. **Met** (`qemu:U67`,
  fork `39032f6`; fork tests `test_template_param`,
  `test_template_member_typedef`, `test_template_param.py`, and the
  plain `test_basic_cplusplus_output`; C output unchanged).
- C++ records follow `qemu:D32` option A. A C++ `struct` with a child
  C does not have (a member typedef, record or enum, a method, a
  constructor, a static member or an access specifier) is a
  `cppclass`. Fields, anonymous records, attributes and a tag that an
  elaborated field type declares in the enclosing namespace (`struct X
  *p;`) keep it a struct. A C struct is never a `cppclass` (the test
  is on the record's language), and a union keeps `cdef union`.
  **Met** (`qemu:U176`, fork `a355ba9` on `3417a70` (branch
  `u176-b3-cppclass`); fork tests `test_cxxrecord`, the plain
  `test_basic_cplusplus`, the updated `test_nested_record`,
  `test_utils_loops`, `test_direct_fn`, `test_classify`; no U7 golden
  changed, all U7 fixtures are C).
- A field or variable of an rvalue reference type (`T&& tt`, `extern
  int &&rvar`) has no Cython declaration syntax. It is commented out
  under `# pxdgen: unsupported: field tt has the rvalue reference type
  T &&, which Cython cannot declare`. It is not mapped to an lvalue
  reference, which would change its type. A parameter `T&&` is left
  as it was (Cython accepts it with a warning). **Met** (`qemu:U176`).
- A C++ namespace module declares only its own namespace. A
  declaration of another named namespace of the main header is
  cimported from that namespace's module, under the name the
  declaration naming it uses: `from Foo.cplusplus cimport D as Foo_D`,
  `from Bar.cplusplus cimport BarInt as Bar_BarInt`, `from
  Foo.cplusplus cimport B as Foo_B` for `Foo_B.Dataset`. The module
  path is the namespace's directories plus the header's module path,
  where the generator writes that pxd. Before, the collector forwarded
  `BarInt` and `B` into `Bar::Baz`, C++ names that do not exist, and
  the `Foo_`/`Bar_` names were never declared. A declaration of a
  named namespace outside the main header (`std::basic_string` under
  `std::string`, the `std::vector<int>` specialization under a member
  typedef, `std::size_t`) is no longer forwarded into the namespace
  either; `libcpp`/`libc` imports and Cython's builtin `size_t` cover
  the fixture shapes. A global-namespace declaration named from a
  named namespace keeps its previous rule. **Met** (`qemu:U176`;
  `test_cxxrecord`, `test_basic_cplusplus`, `test_classify`
  `f1_cxx_typedef`/`skip2_main`: an `N::T` named from the global
  namespace becomes a `CIMPORT` (`Import namespace`), not a live
  `Forward_Decl 2.2` forward; `classify_finish` still labels it 2.2
  before the collector converts it). A declaration of another named
  namespace outside the main header (`Other::T` in a sibling header,
  named from the `Mine` module) is not imported or forwarded: no module
  of the run declares it, so every field, variable, function and
  typedef spelling it (directly, in a template argument or a function
  part) is commented out under `# pxdgen: unsupported: ... names
  Other::T, of another C++ namespace outside the main header, which is
  not declared`, and a declaration naming such a typedef is commented
  out with it (`is_alias_unsupported`); a standard name cimported from
  `libcpp`/`libc` is not affected. **Met** (`qemu:U286`, fork
  `1072a60`; `test_foreign_ns`). Residual follow-up: an inline-namespace
  cross-namespace cimport uses the folded module path (`qemu:U288`).
- A pointer template argument keeps its `*`, so `std::vector<const
  char*>` is `std_vector[const char*]`, not `std_vector[const char]`
  (the U67 fidelity residual). A reference argument still loses its
  `&`. **Met** (`qemu:U176`; the `B.foobar` call in the
  `test_basic_cplusplus` g++ stub).

### 4. Bitfields and anonymous members

- A bitfield must either preserve its width semantics or be marked
  explicitly as a plain member. Silent width loss is not acceptable for
  register and device state. **Violated.**
- A C11 anonymous union/struct member must be hoisted into the parent
  or be marked unsupported. It must not be silently dropped. **Met**
  (`qemu:U154`, fork `2afb78c`; U7 `s07_anon_member`, `q_arm_cpu`): its
  members are declared in the parent's body, in its place, recursively
  through nested anonymous members, and its `pxdgen_anon_<parent>_<i>`
  type is still declared. A member whose names would be declared twice
  in the parent (C rejects a duplicate member; Cython's keyword renaming,
  `type` -> `_type`, can still collide) is commented out whole under a
  `# pxdgen: unsupported: anonymous ... member ... not hoisted` note.
  A C++ anonymous union or struct member is not hoisted; it is out of
  the C11 contract, and since `qemu:U156` (fork `1bf47fd`) the parent
  declares `# pxdgen: unsupported: C++ anonymous ... member ... not
  hoisted` with the anonymous body commented out, instead of dropping
  it silently. Before `qemu:U154`, `FxS.ai`/`af` were absent and
  `&s.ai` failed Cython with `Cannot convert 'FxS *' to Python object`.
- A named field whose type is an anonymous record (`struct { int x; }
  s1;`) is declared with a synthetic type whose Cython cname names the
  real C type, `__typeof__(((Owner *)0)->path)` (`qemu:U161`, D31, fork
  `6e55142`; fork test `test_anon_member`). The path covers a plain
  field and a field promoted through C11 anonymous members; the U155
  hoisted-copy marker is retired for that shape. An anonymous union
  takes `ctypedef union` (`cdef union X "..."` would emit
  `union __typeof__(...)`). The owner of a union is spelled as C names
  it: `union U` for a tagged union, the typedef name `UT` for a union
  with no tag named by a typedef (`__typeof__(((UT *)0)->s)`;
  `qemu:U167`, fork `38ebb6a`; before, `union UT`, which C does not
  have). The cname is GCC/Clang-only (`__typeof__`,
  C23 `typeof`), the compilers QEMU supports. A declarator no member
  path spells, and a C++ anonymous member, keep the explicit
  `# pxdgen: unsupported` marker; no `pxdgen_anon_` name is written
  into C. Before, the field named the synthesised
  `pxdgen_anon_<...>` type and a by-value conversion of the parent
  (`cdef Two d; return d`) failed gcc with `unknown type name`.
  **Met.**
- An empty anonymous record used as a named field (`struct {}
  end_reset_fields;`) is declared once, under its `pxdgen_anon_<parent>_<i>`
  name, like an anonymous record with members; it is not a `struct X;`
  forward (`Forward_Decl 3`), which could only spell clang's raw
  `struct (unnamed at <path>)`. The collector's leaf rule records
  nothing for an anonymous record. **Met** (`qemu:U146`, fork
  `304dd32`; U7 `s26_empty_anon_struct`; before, the raw forward
  failed Cython with `Syntax error in struct or union definition` and
  leaked a host path).
- A named record or enum defined inside a record body in C (`struct
  ARMISARegisters { ... } isar;` in `ARMCPU`) belongs to the enclosing
  scope, as C says and clang's semantic parent records: it is declared
  once, at the namespace level under its own tag, after the definitions
  nested in it and before the record that contains it, and every
  reference names it bare (`ARMISARegisters isar`). A file-scope
  forward typedef of the same tag does not forward it opaque beside the
  definition, and a definition without a declarator is the same case.
  A definition reached through an anonymous record is hoisted too, but
  a top-level anonymous-record variable still declares its anonymous
  block before the hoisted type, which Cython rejects (a known
  residual); a tag first declared as a pointer field before its
  definition may still keep the pre-existing opaque forward, which
  Cython accepts. **Met** (`qemu:U148`, `qemu:U138`, fork
  `62a2ed6`; U7 `s27_nested_record_def`, `q_arm_cpu`; before, the
  definition was a `ctypedef` nested in the outer struct body, the
  field `ArchCPU.ARMISARegisters`, and Cython failed with `Expected an
  identifier, found 'ctypedef'`).
- A C++ member type (`S::X`) keeps its record scope (`qemu:D32` option
  A, signed 2026-12-20). A struct with a member type is a `cppclass`
  (section 3), so the member type is declared in it and named `S.X`.
  In a `cppclass` body, a member struct is declared `cppclass X`, a
  member union `union X` and a member enum `enum X` with each
  enumerator's C++ name as its cname (`K_A "Foo::WithMember::K_A"`,
  `...::E::K_A` for a scoped enum). Cython spells these with the C++
  name. It gives a nested `ctypedef struct`/`ctypedef union` and a
  nested enumerator mangled C names of their own
  (`__pyx_t_10WithMember_Node`), and it rejects `cdef enum`/`cdef
  union` there. A member type of a class template specialization keeps
  its template arguments (`A<int>::Inner` is `A[int].Inner`, not
  `A.Inner`). A member type is never forwarded at namespace scope (the
  old `cppclass Inner`/`ctypedef struct Inner` forward named a C++ type
  that does not exist). A member type defined outside its class
  (`struct Outer::Inner { ... };`, `enum E::Kind : int { ... };`, a
  member of a class template or of an explicit or partial
  specialization) is neither nested nor declared. Its definition is
  commented out under `# pxdgen: unsupported: C++ member type
  N::Outer::Inner defined outside its class is not declared`. Every
  field, variable, function and typedef that spells it, a type declared
  in it, or a member typedef or alias of it (`Outer::Inner::T`) is
  commented out under `... names N::Outer::Inner, a C++ member type
  defined outside its class, which is not declared`. A declaration
  naming such a typedef is commented out with it (`is_alias_unsupported`,
  no marker of its own). Member typedefs of other records are
  unaffected. **Met** (`qemu:U287`, fork `a5f12e8`;
  `test_cxxrecord.OutOfLineNested`). Nested in a union, which Cython
  cannot nest
  into, a member type's definition and every declaration naming it are
  still commented out under a `# pxdgen: unsupported: C++ member type`
  note. **Met** (`qemu:U176`; fork tests `test_cxxrecord`, which
  compiles a stub with g++, `test_nested_record` and the plain
  `test_basic_cplusplus`; the `test_direct_fn` C++ fixture's `Outer` is
  now a union, so it still covers the marker). Residuals, outside U176:
  an enum member of a class template takes the cname without the
  template arguments; `typedef union { ... } E;`/`typedef enum { ...
  } D;` in C++ is still spelled `union Foo::E`/`enum Foo::D`, which g++
  rejects (`qemu:U174`), so the `test_basic_cplusplus` stub does not
  name `D`, `E` or `Bar::A.foo_d_enum`.

### 5. Functions and variadics

- A variadic function and a variadic function-pointer type keep `...`
  regardless of the trailing attribute form, including a parenthesised
  `G_GNUC_PRINTF` (`qemu:U200`, fork `7805b22`; fork test
  `test_fnptr_variadic_qualifiers`; U7 `s08_variadic_attr` F9 closed,
  `q_qom_object`/`q_qapi_error`/`q_cpu` gain `...`). **Met.**
- A no-prototype function has no `...` of its own even when its
  result declarator is variadic: `void (*getk2())(int, ...)` stays
  `void (*getk2())(int, ...)`, not `getk2(...)` (`qemu:U198`, fork
  `99072c8`; fork test `test_complex_fnptr`). **Met.**
- A function declared through a function typedef keeps its prototype
  and `...`: `typedef int vfn_t(int, ...); vfn_t td_v;` emits
  `int td_v(int, ...)`, not `int td_v()` (`qemu:U210`, fork
  `3417a70`; fork test `test_typedef_fn`). **Met.**
- `static inline` functions, macro-expanded helpers (`OBJECT_DECLARE_*`,
  `REGISTER_ARRAY`, autoptr functions) are emitted as ordinary
  prototypes. Whether that is wanted is an open choice (g), not a
  silent generator side effect.

### 6. Macros

- Off by default. When enabled, only forms that compile may be emitted.
  D14: an object-like macro that is a constant expression is declared
  `const <canonical C type> NAME` without a value; function-like, empty
  and non-constant macros are dropped and reported. **Met** since
  `qemu:U83` (forks `79e0363`, `8d6a784`); function-like declaration
  macros (`REG32`/`FIELD`) are not emitted. Their instantiations are
  declarations, not macros: each expands to anonymous enums, whose
  constants the generator emits as typed `const` declarations without
  `-f defines` (D24 as amended, `qemu:U64`; see b, "Register
  constants"). **Met** since fork `afd2626` (U7 `s22_regmap`).
- An unknown `-f` value is an error. **Violated** (silently ignored).

### 7. Target and host-ABI content

- Target-dependent headers go into a separate tree or a tagged path, so
  two targets cannot collide on one `.pxd`. **Open choice (f).**
- Host-ABI types (`__uint64_t`, `__int128`, glib types) are mapped to
  libc/Cython spellings or rejected with a diagnostic. **Partially
  violated.** 128-bit integers are closed by `qemu:U119` (fork
  `8d3c2fc`): a typedef of `__int128`/`unsigned __int128` renders as a
  Cython `long long`/`unsigned long long` ctypedef (the C names the
  typedef, so its size and ABI are the compiler's), and the bare
  keyword is rejected as a commented-out declaration in every
  declarator position (fork `3a0eb16` adds K&R function pointers,
  `_Atomic` and `__typeof__`). The rejection is not yet a stderr
  diagnostic (`qemu:U141`). `system/memory.h` cimports.
- C11 atomic-qualified types are rejected, not mapped (`qemu:U142`,
  fork `9fa7b69`, user decision 2026-12-16): every `_Atomic(T)` (also
  behind a typedef, pointer, array, `__typeof__`, or in a function
  result or parameter) is commented out under a `# pxdgen: unsupported:
  ... has the C11 atomic type ...` marker, and declarations naming a
  rejected atomic typedef are commented out with it; Cython has no
  atomic type and a plain `T` mapping would drop the atomicity.
  Non-atomic output is unchanged; no current QEMU header uses `_Atomic`.
- Volatile-qualified pointers are mapped, not rejected (`qemu:U200`,
  fork `7805b22`, user decision 2026-12-16): Cython has no `int*
  volatile` declarator, so a module-level helper ctypedef
  (`ctypedef ... pxdgen_volatile_ptr_N`) is generated and the
  declaration is `volatile` on it, with a `[PxdGen] warning:` on stderr
  naming the helper and header (see contract 3). A file-scope
  anonymous-record pointee has no C name for a helper, so its volatile
  pointer stays live without `volatile` and warns once per dropped
  type. No current QEMU header uses the shape.
- The 128-bit mapping is a declaration-layer mapping only. Cython's
  usual arithmetic conversions treat the typedef as `long long`: an
  `Int128 x` mixed with an unsigned 64-bit operand (`x + <uint64_t>y`)
  is typed `uint64_t`, and its Python conversion truncates the 128-bit
  result C computed (`2**100 + 1` returns 1). When mixing with a
  64-bit operand, cast it to the 128-bit typedef (`x + <Int128>y`);
  the fork's `test_int128` pins that idiom with a >64-bit round trip.

### 8. Diagnostics, stdout and determinism

- A clang Error or Fatal diagnostic, or a per-file exception, is a
  non-zero exit with no pxd and no stdout body for the affected
  header. **Met** since F8b (`qemu:U107`, fork `f553207`): the header
  is dropped before generation, the other headers are still handled,
  and `main()` exits 1; the s10/s11 `hard_error` fixtures pin it. A
  clean run is byte-identical.
- The U169 early skip tolerates exceptions a skipped cursor would
  raise (**Met**, `qemu:U170`, fork `325650a`): a cursor outside the
  main header, or one with `location.file` None, is skipped before
  `_child_filter`/`specialize()`, so an exception its specialisation
  would raise (e.g. the Struct member/parameter walk,
  `get_template_params`, `CCursor` address work, `_child_filter`'s own
  `access_specifier`/`is_extra_decl` reads, `RecursionError`) is no
  longer seen; the header no longer fails for a declaration it never
  emits. An unknown `CursorKind` on a file-bearing cursor still fails
  the header (`find_namespaces` reads it first), and an outside type a
  kept declaration reaches is still specialised by the collector and
  still fails. If `.location` or `.file` raises, the filter reports it
  on stderr and drops the cursor; if only `File.name` raises, the
  cursor is kept (not reachable with libclang). `test_child_filter_scope`
  pins both reachable shapes.
- Diagnostics go to stderr; no unconditional stdout. **Violated** by
  the collector debug print. Resolved policy (user, 2026-12-07): normal
  runs are silent; the collector debug output is opt-in through the
  existing `-v/--verbose`, default off, so the generator trace stays
  available for debugging. F8a (`qemu:U65`) implements this; F8b
  (`qemu:U107`, fork `f553207`) closes the hard-error/exit behavior.
  The residual unconditional prints outside the collector are closed by
  `qemu:U66` (fork `003c1be`): the `find_namespaces` dump is `-v`-only
  and the import-resolution and `_child_filter` diagnostics go to
  stderr.
- Same generator state, toolchain, QEMU revision, flags, header batch
  and absolute path produce byte-identical output. Different batches
  must not change a file. **Partially violated** (batch-dependent).
- Concurrent runs must not race on one output directory. **Partially
  fixed** by F8b (`qemu:U107`, fork `f553207`): the `makedirs`
  `FileExistsError` is gone (`exist_ok=True`) and each pxd is staged to
  a temp file and `os.replace`d. Two concurrent whole runs on one tree
  still share the final targets (last writer wins, no partial file).
- The generator records its own inputs in a manifest next to the tree.

### 9. Generated tree is an output

- Never hand-edit a generated tree and call it source. D10 fixes the
  policy: every required declaration is generated; the 2025
  `hw/boards.pxd` edits are regression fixtures.
- The generated tree is not committed as source (D2).

### 10. Build flags

- D12: the generator must accept the build's preprocessing flag set
  through a repeatable `--clang-arg` passthrough. The current CLI
  accepts only `-I`, `-D`, `-i`, `-x`, `-P`; `-isystem`, `-include`,
  `-std`, `-O*`, `-m*`, `-U` and joined forms are misparsed or
  rejected. **Violated** (U53); R1 adds the passthrough.
- The flag source is Meson's `compile_commands.json`; the class per
  tree is choice f (settled: per-target). The `-r`/`-w` and `-i`
  context is recorded separately, not smuggled into the build flags.

### 11. External libraries, intrinsics and system types

The generated tree must also describe the target-independent libraries
the module links and the host/system types QEMU headers expose. This is
not a QEMU-header-only tree:

- **External libraries.** At minimum glib (`glib-2.0`, `gmodule`), the
  forcing case: QEMU's headers use `GHashTable`, `GSList`, `GSource`,
  `gboolean`, `guint*` throughout. The qemu-old prototype generated a
  full `glib-2.0/` tree with `pkg-config glib-2.0 --cflags` and a
  `-D__GLIB_H_INSIDE__` / `-w` profile (`qemu-old/python/pyqemu/README.md`,
  "Generating headers"); it also generated `ffi` from libffi. The
  current U9 rule does neither. The library set, the delivery through
  Meson dependency objects (not a shell pkg-config call) and the
  package placement are `qemu:U63`.
- **Target independence.** These trees are host libraries: generate
  them once per build, not per target, and link the extension against
  the same Meson dependencies. They sit alongside the per-target QEMU
  trees under the `pyqemu` package (e.g. `pyqemu/glib-2.0/...`).
- **System and intrinsic types.** `stdarg.h`, `stdint.h`, `stddef.h`,
  `__builtin_*` and `__int128` must be mapped or rejected explicitly
  (choice g); Cython's `libc.*` and the C compiler's predefined macros
  are the inputs. A system header that is not available on the host is
  a hard error, not a silent `int`.
- **Linkage.** The final Cython extension must link the same libraries
  QEMU links (`glib`, `gmodule`, `pixman`, and libffi where QEMU uses
  it). The Meson rule supplies include/define flags to pxdgen and
  link/compile dependencies to the extension from one dependency set.

Surveyed in `qemu:U63` (probe 2026-12-09; details, commands and
outputs in [`pxdgen-external-libraries.md`](pxdgen-external-libraries.md)):

- **Set.** glib and gmodule are the supported libraries: the manifest
  headers reach 88 glib headers (including `gmodule.h`) and
  `glibconfig.h`, and no pixman or libffi headers. They get one
  target-independent tree, `pyqemu/glib-2.0`, scoped to the headers the
  Cython files actually use (qemu-old precedent), not all reached
  headers; the survey's 80-pxd tree proves the recipe. `gmodule.pxd` is
  always generated; only the gmodule **link** follows
  `gmodule.found()`. pixman gets a tree (class `system`) once a
  manifest header reaches `pixman.h`. libffi gets one only if TCI
  becomes a binding target.
- **Flags.** From the `compile_commands.json` entry of the `common`
  class anchor, which carries glib through `add_project_dependencies`.
  `meson introspect --dependencies` misreports same-name dependencies,
  and a dependency object has no flag accessor; both are rejected.
- **Generation.** The 2025 directory command is unusable after D15: it
  emits clang errors and silently degrades types (`GError**` →
  `int**`). The working recipe is pxdgen file mode per header, with the
  umbrella context rebuilt by forced includes, excluding
  `glib-autocleanups.h`. The survey's full run gives 80 pxds, 0 clang
  errors, repeat-identical output, 80/80 cimport and C, and 0
  differences against a per-umbrella declaration-set check; the
  production tree is filtered to the consumer-used headers.
- **Layout.** Each tree is a Cython include-path root, never a package
  component (`cimport glib.glist`, `-I <build>/pyqemu/glib-2.0`). The C
  compile must include `glib.h` first, which `-include qemu/osdep.h`
  (section 2) already does.
- **Link.** The extension uses the target's `arch_deps`, the same
  objects `qemu-system-<target>` links, so `glib`/`gmodule`, `pixman`
  and TCI's `libffi` follow QEMU's configuration without a hand list.

Signed and limits:

- **glib API floor (D16: option a).** The tree declares the host API
  for the used headers. QEMU's `glib-compat.h` pins 2.66 and poisons
  `g_list_sort`/`g_slist_sort`; every C compile includes
  `qemu/osdep.h` first and the wrapper must not call or re-export
  those or post-2.66 names. The C compiler enforces the floor; see
  [the note](pxdgen-external-libraries.md#glib-api-floor-d16-option-a).
- **Forced-include rebuild.** It can silently lose ancestor text that
  comes before an `#include`. For glib 2.88 the declaration-set check
  found no name differences; types are not compared.
- **Not built yet.** The QEMU Meson wiring and the full extension link
  are follow-ups.

## Choices (settled 2026-12-07)

The user settled the remaining choices on 2026-12-07. The options and
evidence are kept so the tradeoffs stay visible; each resolved section
names the chosen option.

### 0. Canonical flag profile (resolved: D10)

D10: derive the flag set from the QEMU Meson build per target. The
minimal and recovered profiles are historical comparison inputs; U53
produces the extraction procedure and U7 pins the result. No 21 lane
unless separately requested.

### a. Cross-header type identity (blocks U7/U12)

**Resolved 2026-12-07: a1 (local opaque re-declarations).** The shared
`qemu/typedefs.pxd` of a4 would itself be target-dependent in general:
the recovered per-target profile force-includes `cpu.h` and target
`-I`/`CONFIG_*`, so a "shared" file is only shared if generated with a
target-independent compile class and a restricted header closure. a1
avoids that question; each target tree carries its own `typedefs.pxd`.
The cross-target comparison was measured as `qemu:U62` (2026-12-12,
fork `547f46f`): under the D10 classes the common/system set is
target-independent and byte-identical across `arm-softmmu`,
`aarch64-softmmu` and `x86_64-softmmu`; `arm` and `aarch64` share the
`libsystem_arm` anchor, so their whole trees are identical. The
manifest lists only `target/arm/cpu.h` as `system_target`, so the x86
tree has no target pxd. The one common-header stub failure is `U92`
(a bare struct rendered as `ctypedef`), target-independent; U92 closes
it (contract 3: a tag with no same-name typedef is `struct X:`). a1 holds
for this target set; F3/F4 are closed and the C11 part of F5 is closed
by `U154`. The duplicate generation cost (~26 s CPU per target;
`aarch64` repeats `arm` fully) is the input to `qemu:D30`. See
[`pxdgen-cross-target`](pxdgen-cross-target.md).

**Directory mode (2026-12-08, D15): option 8.** In a multi-header
`-r`/`-w` run the collector's scope is the main header only: every
non-main header is external, exactly as in file mode.
`Namespace.valid_headers` keeps its meaning for `find_namespaces` and
`import_strings`; only `DeclCollector` gets the restricted scope,
passed explicitly and not silently reusing the name. This is the
a1-consistent reading: directory mode changes which files are
generated, not the output semantics. U54's closure then covers a
typedef defined in a sibling parsed header, and F3
(`ram_addr_t`/`hwaddr` under `-w`) closes with the same change.
`q_boards_rw` is byte-identical to the file-mode `q_boards` (U88, fork
`0086fc7`). U89 (fork `69f2537`) removed the classifier rules only a
parsed non-main header reached: `Import 1.5` in `classify_type_ref`,
`Imported 3` in `classify_leaf` and `Imported 2` (underlying) in
`classify_finish` for a project declaration. Those three labels now
mean a standard-library import only. `Skip 2` is kept: a main-header
record reached as the child of a main-header typedef that no root
visits (a C++ namespace typedef chain) is still dropped by it, and
`Forward_Decl 3` (a member-less main-header record; not an anonymous
one, `qemu:U146`) is unchanged. The
classifiers assume the collector scope is `{main_header}`. A
declaration in the main header is the namespace's own even when its
name is a standard-library one (`struct tm;`, `typedef int
sig_atomic_t;`): when the collector reaches it as a root it is
declared locally, and `Imported 3` applies only outside the scope
(`qemu:U102`, fork `cf0393d`; before, the import had no parent and the
header failed). A repeated forward of a type already imported from a
standard header stays shadowing-filtered and keeps its import.
A standard-library import declared in a parsed non-main header is
cimported from that header's own pxd, which needs its module path.
When the header has none (`-r -w` on a file outside every `-P`),
`import_strings` writes the `libc`/`libcpp` cimport file mode writes
(D15), so a typedef's underlying type, a struct field or a variable
naming the type resolves; the direct extern parameter loaded without
it and is unchanged in shape. The fallback is skipped when the
namespace already declares the name (a forward such as the U54
closure's `Forward_Decl 2.2` alias): declared or cimported, never
both (`qemu:U103`, fork `7f2c169`; before, no import was written and
the cimport failed with `'sig_atomic_t' is not a type identifier`).
The same `libc`/`libcpp` cimport, under the same guards, is written
when the header has a module path but `get_import_string` writes no
import because the importer is a forwarded typedef in the same file
(`typedef sig_atomic_t *counter_p;` beside `typedef int
sig_atomic_t;` in a parsed sibling): the namespace does not declare
the name, so the pxd cimports it as file mode does (`qemu:U147`, fork
`3956b57`; U7 `s25_same_file_std_alias`). The same-file warning stays
on stderr. The `s19` closure (`counter_t`, a scalar typedef) declares
`sig_atomic_t` itself (`Forward_Decl 2.2`) and gets no cimport.
It is an import-layer rule: no collector decision changes.

U60 (fork `0adfa56`) applies the cycle rule at the Finish site too:
`classify_finish` skips the `Forward_Decl 2.2` underlying alias when
the underlying typedef's definition is a main-header top-level child
(`utt_decl in DeclCollector.children`); the outer `Forward_Decl 2`
remains. `Forward_Decl 2.2` therefore only names an underlying typedef
defined outside the children, as in the `fd22` fixture.

1. **Local opaque re-declarations (current).** Cython 3.3.2 accepts
   same-name structs across modules, so pointers work today. Needs the
   F1 self-shadow fix, F4 elaborated-tag handling and F3
   duplicate-scalar cleanup. Relies on an undocumented Cython
   behaviour; pin Cython.
2. **Transitive cimports** (the pre-`246b7af` style). One canonical
   declaration. Risks import cycles; the prototype's 982 "not a type
   identifier" errors came from this style (`pyqemu-prototype.md:190`).
   Needs a cycle-breaking rule.
3. ~~**Hand-written common pxd**~~ — excluded by D10: no hand-made
   declarations in the generated layer. A generated `qemu/typedefs.pxd`
   is option 4.
4. **Hybrid:** generate `qemu/typedefs.pxd` once and use opaque
   declarations elsewhere.

The choice decides whether field access is fixed by the generator or
by a hand layer, and what U7's goldens must prove.

### b. Macro emission (blocks U7/U8)

**Resolved 2026-12-08: D14 (typed declarations without a value),
superseding b2.** b2 (2026-12-07, `qemu:U70` fork `d4a5dcc`/`bcf8df1`,
widened by `qemu:U74` fork `66bc744`) emitted only an object-like
macro whose body was one numeric literal, optionally signed and
parenthesised, with its value. It dropped every expression, so most
useful constants were lost: the U81 audit of the 15 binding headers
found 89 emitted and 580 dropped (369 non-numeric, mostly `(1U << n)`
and `(1ULL << n)` bitmasks). Raw initializers cannot be the general
route, because Cython rejects C cast syntax and unresolved alias names.

D14 is implemented by `qemu:U83` (fork `79e0363`, review round
`8d6a784`). With `-f defines`,
each object-like macro of the main header that is a valid constant
expression is emitted as `const <canonical C type> NAME`, with no
initializer. The C compiler evaluates the macro body wherever the
generated C code names it, so the value never passes through Cython.
Cython 3.3.2 accepts the form for every type below, and so does gcc,
both in the fixtures and with the anchor profiles.

- **Type probe.** The namespace builds a probe source in memory, as a
  libclang unsaved file named next to the header that is never
  written to disk. The source includes the main header and declares
  `static const __typeof__(NAME) __pxdgen_probe_N = NAME;` for each
  candidate, one per line. Under `__cplusplus` the declaration is
  `static constexpr`, because C++ `static const` also accepts a
  dynamic initializer such as `f()`. The probe is parsed with the main
  parse's arguments plus `-Wno-error -Werror=integer-overflow
  -Werror=shift-count-overflow -Werror=shift-overflow`. A build
  `-Werror` therefore cannot reject a constant that only warns, but
  overflow and out-of-range shifts, which gcc `-Werror` rejects where
  the macro is used, still fail. `-w` is not used, because it would
  silence the targeted errors as well. A specific `-Werror=<x>` passed
  through `--clang-arg` still applies to the probe.
  The type is the canonical type of each VarDecl. A probe with an
  error on its line, or with no VarDecl, is not a constant. When any
  probe in the shared parse fails, the accepted names are parsed again
  on their own, and each rejected name is parsed once alone. Only the
  solo parse decides a rejection, so a broken body (even a `_Pragma`
  that poisons the probe) cannot cost a valid macro after it. If
  libclang cannot load a probe at all, that is reported once on stderr
  and its candidates are dropped as `probe-failed`. The probe is a
  separate translation unit and only queries types: the main parse,
  the collector, the trace and every non-macro line stay the same
  (fork `test_probe_is_a_type_query_only`; on the 15-header set with
  `-f defines`, every non-macro line matches `66bc744`). A namespace
  with no candidates runs no probe, which covers `registerfields.h`.
- **Type spelling.** Only builtin spellings are emitted, never a
  typedef name:
  `char`/`signed char`/`unsigned char`, `short`/`unsigned short`,
  `int`/`unsigned int`, `long`/`unsigned long`,
  `long long`/`unsigned long long`, `float`, `double`, `long double`,
  `_Bool` as `bint`, an unscoped enumeration as its underlying
  integer type, and a narrow `char` array or pointer to `char` (a
  string literal) as `const char*`. A C++ scoped enumeration does not
  convert implicitly and is `unsupported-type`. `sizeof` and `size_t` casts are
  `unsigned long` on the x86-64 host. The probe types the result of
  the expression, so it can be narrower than the old literal rule:
  `42` is `int`, not `long`, and `0x1F` is `int`, not
  `unsigned long`.
- **Still dropped and reported**, once per macro, in source order, on
  stderr without `-v`, and only for a header that is written:
  `[PxdGen] warning: dropped macro NAME (REASON) at FILE:LINE`.
  - `function-like`: no change from b2.
  - `empty`: no tokens, or only parentheses. This includes include
    guards.
  - `non-constant`: a type name, a storage class or `typedef`, a
    declaration fragment, a variable, a function designator, a C++
    non-constexpr call, an undeclared or `#undef`'d name, a
    top-level comma (`1, 2` splits the probe declarator), integer
    overflow or an out-of-range shift (`0x7fffffff + 1`, `1 << 32`,
    `4 << 30`), a compound literal, or a body containing `;`, `{`,
    `}` or unbalanced `()`/`[]`. Bodies in the last group are
    rejected without a probe. A parenthesised comma expression,
    `(1, 2)`, is a valid constant expression and is emitted. So is
    `1 << 31`, which gcc does not reject at its default warning
    level.
  - `unsupported-type`: a constant whose type has no builtin
    spelling, such as `void *`, other pointers, `__int128` or a
    struct.
  - `string`: wide and UTF-16/32 string literals. Narrow strings are
    emitted.
  - `redefined`: an earlier definition of a name that the header
    `#undef`s and defines again. Only the last definition, the one
    in force after the header, is declared.
  - `redeclared`: a macro whose name the namespace already declares,
    such as an enum member, a function or a type (`#define X X`).
    These are not probed, so Cython never sees the name twice.
  - `probe-failed`: the probe translation unit could not be loaded.
- **Properties of emitting the C body.** These are known and are not
  rewritten.
  - The body keeps its C meaning, including precedence. The C
    compiler substitutes the macro tokens where the Cython-generated
    C names the constant. For `#define U 1 + 2`, the Cython
    expression `U * 2` compiles to C `1 + 2 * 2`, which is 5, exactly
    as in C. None of the 15 binding headers has an unparenthesised
    operator body among its emitted macros. A wrapper that needs a
    value should read the constant into a typed variable first.
  - A null pointer constant of a char pointer type, `((char *)0)`, is
    declared `const char*` like a string literal. The probe types
    the expression but cannot see its value, and converting a NULL
    `const char*` to a Python object dereferences NULL. None of the
    15 headers has one.
- **Measured** (U83, `/tmp/opencode/u83/u83-scan.py`, 15 headers,
  `-f defines`, rc 0 on all): 491 emitted and 186 dropped, against 97
  and 580 for the same corpus at `66bc744`. U81 reported 89 emitted
  because its counter missed multi-word types. The drops are 163
  `function-like`, 17 `empty`, 4 `non-constant` and 2 `redefined`.
  The non-constant ones are the `memory_ldst` template parameters
  `ARG1`/`ARG1_DECL` in `system/memory.h` (`#undef`'d), the
  compound literal `MEMTXATTRS_UNSPECIFIED` in `exec/memattrs.h`,
  and `SCTLR_TWEDEL` in `target/arm/cpu.h`, which uses the undefined
  `MAKE_64_MASK`. There are no `unsupported-type`, `string`,
  `redeclared` or `probe-failed` drops. The review round (`8d6a784`:
  constexpr probe for C++, targeted overflow errors in place of `-w`,
  solo re-probe, `redeclared`) changes none of these 15 outputs: the
  same 491 lines and the same drops.
  For each header, a stub that uses every emitted constant cythonizes
  and compiles with the anchor's gcc profile. Every constant b2
  emitted is still emitted.
- **Not covered.** Python visibility is out of scope: the
  declarations are `cdef`-level, and a generated `.pyx`/`.py`
  constants layer needs its own decision. The function-like
  `REG32`/`FIELD` declaration macros stay dropped. The instantiated
  `A_*`/`R_*`/`_SHIFT`/`_LENGTH`/`_MASK` constants they expand to
  come from a header that instantiates them (D24, below).
  `registerfields.h` itself yields a valid pxd with an extern block of
  `pass` (38 `function-like`, 1 `empty`), and its U9 coverage is
  `qemu:U55`.

**Register constants (D24, signed 2026-12-09, amended 2026-12-10;
`qemu:U64`).** Hybrid by layer:

- **Bindings tree (E2).** The `A_*`/`R_*`/`_SHIFT`/`_LENGTH`/`_MASK`
  constants are generated from a header that instantiates
  `REG32`/`REG8`/`REG16`/`REG64`/`FIELD` from the real
  `include/hw/core/registerfields.h`. The synthetic register-map
  header of U7 `s22_regmap` is the contract case (every `REG8`/
  `REG16`/`REG32`/`REG64` width and the 64-bit mask). Real device
  headers are opted in one by one: the first is
  `include/hw/rtc/xlnx-zynqmp-rtc.h` (`qemu:U106`; system class,
  `hw/rtc/xlnx-zynqmp-rtc.c` anchor, `-f defines`), listed in the
  "Device register maps (opt-in)" group of
  `scripts/pxdgen-headers.txt` and covered by the U7 fixture
  `q_xlnx_zynqmp_rtc` (100 typed constants, the bit-31
  `R_CONTROL_BATTERY_DISABLE_MASK` as `const unsigned int`). The
  production header set stays that opt-in list, extended one header
  at a time with a fixture, not every device in the tree.
- **Machine metadata (E5, `qemu:U22`).** SVD stays the source of the
  machine register map. Cross-checking the values for a device that
  both an instantiated header and an SVD file cover is a follow-up for
  E5/U22; no such check exists yet.
- **Rendering (amendment, fork `afd2626`).** Each instantiation
  expands to a namespace-level anonymous enum. When no declaration
  names such an enum as its type, its constants are declared
  `const <C type> NAME` with no value, as D14 macros are. The C
  compiler supplies the value wherever the generated C names the
  constant. The type is the enumerator's canonical type, mapped by the
  D14 spelling rule (`Macro.cython_type`). In C an enumerator has type
  `int`. When its value does not fit `int` (GNU C, C23), it takes the
  enum's underlying type: `unsigned int` for `0x80000000`, `long` for
  an enum mixing `-1` and `0x80000000`, and `unsigned long` for
  `0xffffffff00000000` on the LP64 host. On a 32-bit `long` target the
  type is `unsigned long long` (libclang, `-target i386-linux-gnu`).
  An MSVC target gives `int`, because of MS compatibility, and is out
  of scope. In C++ an enumerator has the enum type and is declared as
  its underlying integer type.
- **Why not the enum block.** At fork `003c1be` each enum became
  `cdef enum pxdgen_anon_toplevel_N:` / `NAME = value`. Those names
  are synthesised: C has no such type. Cython types any expression on
  the constant as that enum, so the generated C does name it, for
  example `__Pyx_PyLong_From_enum__pxdgen_anon_toplevel_0(A_CTRL)` for
  a `def` that returns the constant. gcc rejects that code ("type of
  formal parameter 1 is incomplete"). A stub that only adds constants
  into typed C variables compiled, and hid the defect.
- **Still the enum block.** The synthesised enum is kept for an
  unreferenced anonymous enum at struct scope and for an unreferenced
  one whose enumerator type has no builtin spelling. Named enums and
  typedef-named anonymous enums (`typedef enum { T_A } T;` gives
  `cdef enum T:`) do not change.
- **Referenced anonymous enum (qemu:U108, fork `547f46f`, D24 amended
  2026-12-12, route a).** An anonymous enum that a variable or field
  names (`enum { V_A = 2 } v;`, `struct S { enum { F_A = 3 } f; };`)
  gets no enum block either. Its enumerators are typed constants as
  above (`Enumeration.constant_lines()`, the same widths), and the
  declaration takes the enum's underlying integer type
  (`enum_type`, mapped by `Macro.cython_type`), keeping its pointer
  and array tokens: `const int V_A`, `extern unsigned int v`,
  `const int F_A`, `ctypedef struct S:` / `unsigned int f`. In C the
  underlying type clang reports is the enum's GCC-compatible type, so
  reading, writing, `&v` and `&s.f` (as `unsigned int *`) compile with
  `-Werror=incompatible-pointer-types -Werror=pointer-sign`. This is
  layout- and ABI-compatible, not type-identical. In C++ the enum is a
  distinct type: a read compiles, `&v` into `unsigned int *` fails
  (`cannot convert '<unnamed enum>*' to 'unsigned int*'`), and so does
  writing a plain integer (`invalid conversion from 'int'`); both fail
  at compile time. A C++ struct-scope enum's enumerators are members
  (`S::F_A`), so they are commented out under `# pxdgen: unsupported:
  C++ member enumerators of S cannot be declared at namespace scope`
  rather than declared as wrong file-scope names; the field keeps the
  underlying type. When the underlying or an enumerator type has no
  builtin spelling (C++ `enum : wchar_t { W_A } w;`), the enumerators
  and the declaration are commented out under `# pxdgen: unsupported:
  anonymous enum underlying type wchar_t has no Cython spelling`. Later
  anonymous records of the same block are numbered without the dropped
  enum, as with U64. No U7 header has this shape; the regression is
  the fork test `test_anon_enum` (def returns of `REF_A` and `INNER`,
  a variable and a field read and their addresses). At `62a2ed6` the
  same def returns fail `cc` with "type of formal parameter 1 is
  incomplete" (`__Pyx_PyLong_From_enum__pxdgen_anon_toplevel_0(REF_A)`).
- **Header-only run.** `registerfields.h` on its own still gives the
  empty `extern` block (`q_registerfields`): no instantiation, no
  constant.
- **Evidence** (U7 `s22_regmap`, using the `hw/core/register.c`
  profile through the fixture's `profile` key). 22 typed constants;
  `cimport` passes. A stub with `def` functions that return `A_CTRL`
  and the masks C-compiles, and its C `_Static_assert`s pin every
  value, including `R_WIDE_HI_MASK == 0xffffffff00000000ULL`, 8 bytes
  wide. At `003c1be` the same stub fails `cc` with the
  incomplete-type error above. The same rendering changes
  `q_arm_cpu` (571 anonymous enum blocks with 573 members become 573
  typed constants: 545 `int`, 8 `unsigned int`, 20 `unsigned long`),
  `q_main_loop` (`MAIN_LOOP_POLL_*`) and `q_qdev`
  (`DEV_NVECTORS_UNSPECIFIED`). The user accepted this, since the
  rendering is the general rule. Only those three pxds (and their
  `result.json` hashes), the new `s22_regmap` and `golden/PINS.json`
  changed. Every trace, profile and check outcome is unchanged, and
  U7 still has PASS=385 SKIP=6 XFAIL=23.

The options considered for b:

1. ~~No macros; a hand pxd for the constants actually needed.~~
   Excluded by D10; the constants must be generated or omitted.
2. `-f defines` restricted to integer/hex/float, with the rest dropped
   and reported. (b2, 2026-12-07; superseded by D14.)
3. Typed emission: strings as `const char*`, function-like macros from
   an allowlist with a declared signature. (D14 takes the typed,
   value-free declaration for object-like macros and leaves
   function-like ones dropped.)
4. Extract values from `clang -E -dM` and emit only constants whose
   expressions evaluate.

`hw/core/registerfields.h` was the forcing case: the register API needs
its constants. The header yields only the empty extern block; the
constants come from instantiating headers (D24 above).

### c. Ownership and lifetime (resolved: D11 — wrapper layer)

D11: the generated pxd stays raw; the hand-written wrapper layer owns
ref/unref, borrowed pointers and the GIL. The options below are
historical; revisit if the first binding shows otherwise.

1. Not in the pxd; the hand-written wrapper documents ownership per
   API. Simplest, but the low-level API then hides the rule.
2. A comment vocabulary emitted from a side table (`# borrowed: QOM`,
   `# owns: caller-unref`) so the generated text states it without a
   hand layer.
3. Hand-written fragments that wrap or re-declare the subset with the
   ownership notes.
4. Derive from QEMU doc comments (`raw_comment` is unused today);
   coverage is unreliable.

QOM ref/unref, borrowed `Object *` and the GIL boundary must all be
covered; the pyqemu skill forbids a high-level wrapper that hides an
ownership rule the low-level API requires. The stated layer split
(generated pxd = low-level, classes above) points at options 1 or 2;
confirm before implementing.

### d. Error handling (resolved: D11 — wrapper layer)

D11: the wrapper layer owns `Error **` conversion and return
conventions; `error_fatal`/`error_abort` must not be reachable from
Python. The options below are historical.

1. Wrapper-only: no Cython `except` clauses in generated code.
2. A convention table in the hand layer: which functions set `Error **`,
   which return bool, NULL or -1.
3. Generator-emitted `except` clauses plus a shim. This is only correct
   for functions that map to a Python exception; a plain C return code
   is not one.

Also decide whether `&error_fatal`/`&error_abort` may be reachable from
Python at all; they `exit()` or `abort()` (`pyqemu-prototype.md:135`).
The consumer probe uses a local `Error *`, a NULL sentinel and
`error_get_pretty`/`error_free`; that shape works today. The layer
split suggests options 1 or 2; the generated pxd must not emit
`except` clauses without a shim.

### e. Manual deviations (resolved: D10 — generator fixes only)

D10: generated files are never hand-edited; every required declaration
is traced to the generator gap and fixed in pxdgen. The 2025
`hw/boards.pxd` edits are regression fixtures. The options below are
historical.

1. Encode every fix in the generator; zero hand edits. Matches the D2
   spirit, costs generator work for every case. The 2025 tree needed
   exactly two such fixes, both reproducible generator defects, which
   is evidence for this option.
2. A patch/overlay directory applied after generation, reviewed and
   pinned by the fixtures.
3. A sidecar hand pxd per module that overrides or extends
   declarations, plus a rule for which wins.

Also decide where deviations live: the QEMU tree (QEMU-licensed source),
the external GPL-3.0-or-later tool, or the build directory (not
reviewable). The licence of generated text derived from QEMU headers
and the GPLv3 tool is part of this choice, not a settled fact.

### f. Layout and build placement (blocks U9/U12)

**Resolved 2026-12-07: package prefix `pyqemu` (no clash with
`python/qemu`), per-target subtree for the first binding, gated
build-time generation (D13; no checked-in snapshot), and accept
per-target trees for now.** The target-independent/overlay split is a
later optimisation. The external-library trees and their Meson flag
delivery are `qemu:U63`; the `registerfields.h` coverage is `qemu:U55`.

The flag source is fixed by D10 (Meson per target); U53 shows five
compile classes and no single per-target set. D12 fixes the class and
delivery: a per-header class manifest and a repeatable `--clang-arg`
passthrough, with the flags/header set passed through Meson. The tree
layout is now fixed above; the U9 header/define collection remains.

1. Mirror `include/` as the current tree does, or use a package prefix.
   The prototype hit a `qemu` name clash with QEMU's own
   `python/qemu` (`pyqemu-prototype.md:170`).
2. Per-target subtree, or a target-independent tree plus a target
   overlay.
3. Configure/Meson-time generation in the build directory, a checked-in
   snapshot regenerated by a script, or pre-generated per release.
   Build-time generation makes pxdgen and the pinned libclang a build
   dependency; that is a new external dependency and needs an explicit
   user decision.
4. The recovered profile includes `-icpu.h` and target `-I`, so every
   pxd is target-specific. Either accept per-target trees or split the
   target-independent and target-dependent headers (choice 0).

### g. Lower-stakes decisions

**Resolved 2026-12-07: the recommendations below stand**, plus the
requirement that the tree cover intrinsics, system types and external
libraries (section 11; `qemu:U63`).

- Fix the header batch per run, or make each file a pure function of
  its own header and flags. The probes show the batch changes output.
- Emit, filter or allowlist `static inline` functions, `OBJECT_DECLARE_*`
  expansions, autoptr functions and QOM macro expansions.
- Represent bitfield widths and anonymous members, or mark them
  unsupported. QEMU uses both heavily.
- Make unknown flags and fatal diagnostics hard errors.
- Map or reject host-ABI types (`__uint64_t`, `__int128`).

## First-binding reach

The prototype init sequence compiles and C-compiles today for
`qom.object`, `qemu.typedefs`, `qapi.error` and the init headers
(`p_cons2`). The hand-written class layer needs the raw init functions
(`qemu_init_subsystems`, `module_call_init`, `qemu_init_main_loop`,
`cpu_timers_init`, `trace_init_*`, `error_init`, `qemu_init_exec_dir`,
`os_setup_limits`), plus the types below.

Under the minimal profile the blockers are field access, `main-loop.h`,
`boards.h`, `monitor.h`, `target/arm/cpu.h` and `memory.h`. Under the
recovered profile `main-loop.h` and `monitor.h` pass; the remaining
blockers are `boards.h` (F3/F4), `target/arm/cpu.h` (F5) and
`memory.h` (F3/F6), plus Object field access on libclang >= 22 (F1).
These are the first U8 fixes and the first U7 expected-failure cases.

## Fixture implications for U7

- Headers: `qom/object.h`, `qemu/typedefs.h`, `qapi/error.h`,
  `hw/core/register.h`, `hw/core/registerfields.h` (with `-f defines`),
  `hw/core/qdev.h`, `hw/core/qdev-properties.h`, `hw/core/boards.h`,
  `system/memory.h`, `exec/memattrs.h`, `qemu/main-loop.h`,
  `monitor/monitor.h`, `trace/control.h`, `target/arm/cpu.h`, plus
  synthetic C headers for bitfields, anonymous members, variadics,
  function pointers, and the five U52 cases: two-file
  typedef/definition, opaque typedef with no definition, scalar
  typedef in a whitelisted header, tag first declared inside a struct,
  prototype-scope tag.
- The Meson-derived per-target profile (D10) on 23.1.7; the minimal and
  recovered profiles are historical comparison goldens. No 21 lane
  (D10). A trace-capture harness and a byte-identical old-vs-new check
  for every refactor stage.
- The five compile classes (common, system, system_arm, common_arm,
  per-target) and the class-per-tree choice; pin the anchor TU and the
  full flag mapping. Include the argparse traps (`-pthread`,
  `-isystem`, `-std`) as fixtures for the flag-delivery change.
- Each golden pins: the fork commit and the `cursors.py:121` working-tree
  state (content or patch hash), libclang 23.1.7 and matching bindings,
  Cython 3.3.2, Python 3.14.4 with `fork`, the QEMU revision, the
  configured build dir, the full flag list including
  `-i qemu/osdep.h` and the clang resource dir, the batch and file/dir
  mode, and the absolute checkout path (or a path-normalisation check).
- Three validation levels per fixture: byte diff of the pxd; Cython
  compile of a stub that names the declarations; C compile with
  `-include qemu/osdep.h`. A link/runtime test belongs to U12, not U7.
- The fixture set must include at least one case that fails before the
  corresponding U8 fix, and one hard-error case (relative path, missing
  resource dir, fatal diagnostic) that pins the expected non-zero exit.

## Pitfalls

- rc=0 does not mean success: a fatal clang diagnostic writes a wrong
  pxd and exits 0.
- A relative header path produced 0 B in the U50 smoke test but did
  not reproduce under the recovered profile; keep path resolution
  explicit and a fixture.
- The clang resource dir must be passed explicitly, or `stdarg.h` is not
  found and the types are wrong.
- The C compile always needs `-include qemu/osdep.h`.
- Do not rely on same-name struct compatibility across Cython versions;
  pin 3.3.2 or re-probe on upgrade.
- Do not commit generated pxds; do not copy GPLv3 pxdgen code into QEMU.
- The probe used a build dir from the modified `qemu-u51` worktree;
  U7 must use a clean configured tree or record the configuration.
- The 2025 invocation is `gen.sh`, not the README copy; `-icpu.h`
  force-includes `target/arm/cpu.h` and makes every pxd
  target-specific.
- `compile_commands.json` is written at configure time; no build is
  needed. There are five compile classes, not one per-target set; a
  wrong class can emit poisoned identifiers and still write identical
  output with rc=0.
- pxdgen misparses `-pthread`, `-isystem`, `-std`, `-m*`, `-U` and
  joined forms; flags must be mapped or passed through `--clang-arg`.
- The only 2025 hand edits are `hw/boards.pxd:6-7` and `:286`; both
  are generator defects reproduced by the recovered profile.
- Two parallel runs into one `-o` crash with `FileExistsError`.
- libclang 21 and 23 disagree on the canonical underlying
  declaration; 23.1.7 is the target and 21 is a historical comparison
  only.

## Review checklist

1. Choices `a` (a1), `b` (b2), `f` (pyqemu prefix, per-target,
   build-time) and `g` are settled; the alternatives are historical.
2. D10/D11 are applied: 23.1.7 only, Meson-derived flags, no hand
   edits, raw pxd with wrapper-owned lifetime/errors, iterative
   declaration collection.
3. Confirm the contract requirements, or name the ones to relax.
4. Confirm the U7 header set, the Meson-derived profile and the five
   U52 synthetic cases.
5. Confirm that the two stale inferred claims in
   `pxdgen-analysis.md` (cross-module identity at :233; blanket
   variadic loss at :219) are superseded by this note.
6. Approve the U52 refactor stages R0-R7 and the U8 fix order; F3
   waits on choice a (now a1).
7. D12 fixes the per-header class manifest, `--clang-arg` and the
   Meson-native flag/header delivery. The tree layout is settled
   (pyqemu prefix, per-target). Remaining: the U9 header/define
   collection, external libraries (`qemu:U63`) and the cross-target
   comparison (`qemu:U62`).

## References

- `.agents/knowledge/patterns/pxdgen-analysis.md` — baseline analysis;
  two claims superseded above.
- `.agents/knowledge/patterns/pxdgen-refactor-plan.md` — U52: recovered
  invocation, hand-edit evidence, re-run matrix, recursion map and
  refactor stages.
- `.agents/knowledge/patterns/pxdgen-meson-flags.md` — U53: flag source,
  compile classes, derived set and U9 options.
- `.agents/knowledge/patterns/pyqemu-prototype.md` — prototype build,
  manual fixes, cycle and `error_fatal` evidence.
- `.agents/decisions.md` — `qemu:D2`, `qemu:D10`, `qemu:D11`.
- Store tasks `qemu:U6`, `qemu:U7`, `qemu:U8`, `qemu:U12`, `qemu:U14`.
- `docs/devel/qom.rst`, `docs/devel/qdev-api.rst`, `docs/devel/memory.rst`
  — ownership, realize and memory-map rules the bindings must expose.