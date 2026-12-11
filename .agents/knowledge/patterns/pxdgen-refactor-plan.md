# pxdgen refactor plan from qemu-old's tree and invocation

Store: `qemu:U52` · Epic: E2 · Status: reviewed 2026-12-07; D10/D11 applied, a1/b2/f/g settled by the contract · 2026-12-07

## When to Use

Read before `qemu:U7` (fixtures), `qemu:U8` (generator fixes) and any
behaviour change in pxdgen. It records the recovered 2025 invocation,
the only hand-edited generated file, the re-run matrix that separates
flag effects from generator defects, and the staged recursion-to-loop
plan. It is a local design record; QEMU policy stays authoritative.

## Layer scope

- The generated `.pxd` tree is the **low-level** Cython layer:
  `cdef extern` declarations for QEMU types and functions. It is not
  the user-facing API.
- Hand-written `.pyx`/`.py` classes sit above it, together with the
  QEMU initialization sequence those internal objects need. That layer
  is E4 (`qemu:U16`-`U20`); it is not generated.
- The generated layer must expose the raw init functions and types the
  wrappers call (`qemu_init_subsystems`, `module_call_init`,
  `qemu_init_main_loop`, `object_get_root`, `error_*` and friends).
  D11: the generated layer stays raw; the wrappers own lifetime and
  error conventions.
- The user confirmed this split on 2026-12-07.

## Recovered qemu-old invocation

The operative command is `python/pyqemu/gen.sh` (mtime 2025-02-07
11:59:03), not `README.md:41-69`. The README copy is stale: it lacks
`-icpu.h` and uses `$1` instead of `$@`; it was rewritten at 12:19,
after the runs. `-icpu.h` has been in git since `f09c048a50`
(2025-02-04).

The three runs were, from `python/pyqemu`:

- `./gen.sh ../../build/qapi` -> `qapi.log` 11:12:00, 173 parsed;
- `./gen.sh ../../include` -> `include.log` 11:14:39, 1271 parsed;
- `./gen.sh ../../trace/control.h` -> `qemu/trace/control.pxd` 11:59:08.
  The trace whitelist was added to `gen.sh` between the first two runs
  and the third (`62d1bddbba`).

The full flag set of `gen.sh` (**O**):

```sh
pxdgen -x c -v -r -o qemu -p ../.. \
  -P../.. -P../../build -P../../include \
  $(pkg-config glib-2.0 --cflags) $(pkg-config pixman-1 --cflags) \
  -ipthread.h -icpu.h \
  $(awk '/#include/ { print "-i" substr($2,2,length($2)-2) }' \
      ../../rust/wrapper.h | xargs) \
  -I../../host/include/generic -I../../target/arm -I../../tcg/arm \
  -I../../linux-headers \
  -w '../../include/**' -w '../../build/**' -w '../../trace/**' \
  -D_GNU_SOURCE -D_FILE_OFFSET_BITS=64 -D_LARGEFILE_SOURCE \
  -D_DEFAULT_SOURCE -D_XOPEN_SOURCE=600 -DNCURSES_WIDECHAR=1 \
  -D_REENTRANT -DSTRUCT_IOVEC_DEFINED -DCOMPILING_PER_TARGET \
  -DCONFIG_TARGET='"arm-softmmu-config-target.h"' \
  -DCONFIG_DEVICES='"arm-softmmu-config-devices.h"' "$@"
```

- The `awk` expands to 15 `-i` headers from `rust/wrapper.h:50-64`;
  `-ipthread.h` and `-icpu.h` are extra. There is no `-f`, no `-L`
  and no clang resource-dir `-I`.
- Toolchain at generation: libclang 18.1.3 (the `# F:` line in the old
  `qemu/qom/object.pxd` points at `/usr/include/clang/18.1.3/include`)
  with the PyPI `clang` 17.0.6 bindings (`cindex.py:3940` hard-codes
  `libclang-18.so`). The venv's `_pxdgen.py` is a symlink to the fork.
- Trap: `pkg-config glib-2.0` emits `-pthread`; argparse parses that as
  `-p thread`. It is harmless only because `-p ../..` comes later.
- Trap: `-icpu.h` with `-I../../target/arm` force-includes
  `target/arm/cpu.h` into every TU. `include.log` has 245
  `redefinition of ArchCPU`/`cpu-qom` lines for other targets; the
  affected pxds were still written with rc=0.

The reconstructed run used a scratch copy of qemu-old @ `9ec25240c4`,
`fork-wt`, libclang 21 with the 17.0.6 bindings (closest available) and
a pinned 23.1.7 variant. Scratch: `/tmp/opencode/u6b-probe/`.

## The hand-edited tree

Regenerating and diffing the old tree shows exactly **one** hand-edited
generated file: `qemu/hw/boards.pxd`, mtime 2025-02-11 15:00:47. It has
two hunks (**O**):

1. `qemu/hw/boards.pxd:6-7` inserts
   `ctypedef uint64_t ram_addr_t` and `ctypedef uint64_t hwaddr`.
   Without them, Cython 3.3.2 `cimport hw.boards` fails at
   `boards.pxd:197,223,227,273,274` with `ram_addr_t`/`hwaddr` "is not
   a type identifier".
   **Cause (I):** `cursors.py:1252-1273` has no branch for a
   declaration file inside `valid_headers` whose underlying typedef is
   outside it, so the scalar typedef is neither forward-declared nor
   imported; `:1169-1175` silently skips valid-header children, and
   `import_strings` only receives `STD_IMPORTS` names.
2. `qemu/hw/boards.pxd:286` changes
   `MachineState.NVDIMMState* nvdimms_state` to
   `NVDIMMState* nvdimms_state`.
   **Cause (I):** `struct NVDIMMState *` is first declared inside
   `struct MachineState` (`include/hw/boards.h:442`);
   `utils.py:366-409` dots through the lexical parent, and
   `convert_dialect` turns `::` into `.`.

`README.md:113-114` names exactly these two fixes. No other generated
module in `qemu.pyx:11-27` needed editing; the pristine regeneration
cimports cleanly for them. `qemu/qom/object.pxi` is a hand-written stub,
not a generated file; the `glib-2.0/.../gslist.pxi` is tracked;
`__init__.pxd` files are packaging only. The `ffi` trees have no edits;
the `glib-2.0` tree differs only by glib 2.88 drift; `qemu-prev` is an
older generator (between `69ada14` and `5a5d3a7`).

The recovered profile reproduces both hand edits exactly, so they are
generator defects, not semantic workarounds.

## Re-run matrix

Profiles: **U23** = the U6 probe flags with 23.1.7; **U21** = the same
with the 17.0.6 bindings + libclang 21; **R23** = the recovered `gen.sh`
flags adapted to the current tree with 23.1.7; **R21** = recovered
flags with 21. The R adaptation uses the union of the current
`rust/bindings/*-sys/wrapper.h` `-i` set (37 unique headers, U53
correction), `-ipthread.h`,
`-icpu.h`, `COMPILING_PER_TARGET`, `CONFIG_TARGET`/`DEVICES`, and
`-r -w` on `include`, build and trace. The union is 37 unique includes;
U53 records the correction. Data:
`qemu-u51/build-default` (`include/` identical to this checkout).

| Header | U23 | R23 | Verdict |
|---|---|---|---|
| `qemu/main-loop.h` | FAIL `MemReentrancyGuard` | PASS Cython+C | include context; fixed by the `-i` set |
| `monitor/monitor.h` | FAIL `Monitor` | PASS Cython+C | `-w` brings `typedefs.h`; F2 still needed for definitions |
| `hw/core/boards.h` | FAIL | FAIL | `ram_addr_t`/`hwaddr` dropped (F3) + dotted `NVDIMMState` (F4) |
| `target/arm/cpu.h` | FAIL | FAIL | anonymous record named with an absolute path (F5) |
| `system/memory.h` | FAIL `__int128` | FAIL, different class | scalar typedefs + `Int128`/`MemTxResult` + host types (F3/F6) |
| `qom/object.h` | PASS | PASS | — |
| `qemu/typedefs.h` | PASS | PASS | — |
| `qapi/error.h` | PASS | PASS | — |
| Object field access | FAIL on 23, PASS on 21 | same | libclang >= 22 TagType semantics (F1) |

- **O:** U23 is byte-identical to `/tmp/opencode/u6-probe/out3a` for
  7/7 files; R23 is repeat-identical.
- Ablation: `-r -w` alone clears `Monitor` and `MemReentrancyGuard` and
  swaps `__int128` for missing scalars (A1); the `-i` set alone clears
  `MemReentrancyGuard` (A2); `-r -w typedefs.h` clears `Monitor` (A3);
  `-r` alone changes nothing (A4).
- **O:** the U6 "relative path writes 0 B" claim does **not**
  reproduce: `_pxdgen.py:132` applies `abspath`, and both a path
  relative to the QEMU root and the original smoke case produced full
  output. Keep a fixture; do not state it as a current defect.
- **O:** two parallel runs into one `-o` crash with `FileExistsError`
  (TOCTOU at `_pxdgen.py:76-77`, same pattern at `:300-301`).
- **O:** R23 has no clang errors/fatals on the 8 headers; the
  unconditional `Skip in_imports=...` stdout from `cursors.py:1227`
  remains for `boards.h` and `memory.h`.

### U53: Meson-derived flags

U53 derived the build include paths and defines from Meson's
`compile_commands.json`. On the key headers that set is byte-identical
to the U6 U23 profile; the R23 differences in the matrix above come
from `-r -w`, the forced `-i` set and `COMPILING_PER_TARGET`, not
build flags. The build has five compile classes; the class per tree is
a per-header manifest (D12). The current `rust/bindings/*-sys/wrapper.h` union is 37 unique
includes, not 38; it changes only `qemu/main-loop.h`, and
`-i qemu/mem-reentrancy.h` alone is sufficient. `-icpu.h` is not
needed for the key headers.

Root causes:

- `MemReentrancyGuard` is genuinely include-context:
  `main-loop.h:434` uses `struct MemReentrancyGuard *` in prototype
  scope; the definition is in `qemu/mem-reentrancy.h:6-8`, which
  `main-loop.h` does not include. The forced `-i` set brings it in.
- `Monitor` is a classification gap: `typedefs.h:76` has
  `typedef struct Monitor Monitor` with no public definition
  (`monitor/monitor-internal.h:59`); without the whitelist the typedef
  is printed as `# ctypedef Monitor Monitor`
  (`cursors.py:836-840`). `-w` hides it; F2 still fixes the form.
- The Object self-shadow is **not** a flag effect. Under libclang 23,
  for `typedef struct S S; struct S { ... }`, the canonical
  declaration of the typedef's underlying type is the forward
  declaration (line 1), where 21 returns the definition (line 2).
  `cursors.py:1219` `utt.get_declaration()` therefore lands on
  `typedefs.h:82` with `is_def=False`, and `:1131-1142` records
  `Forward_Decl 0`. Fix: `get_definition()` on the underlying
  declaration (F1).
- `-w` trades one failure for another: valid-header scalar typedefs
  are dropped, which is the same gap as hand edit 1.

## What the low-level binding needs

The prototype init sequence (`p_cons2`: `object_get_root`/`object_unref`,
`object_new_with_props` with `&err` and a NULL sentinel,
`error_get_pretty`/`error_free`, `object_class_get_list`) passes Cython
and C under both profiles. The hand-written class layer needs:

- `qom/object.h` + `qemu/typedefs.h` + `qapi/error.h` (pass today);
- the init functions (`qemu_init_subsystems`, `module_call_init`,
  `qemu_init_main_loop`, `cpu_timers_init`, `trace_init_*`,
  `error_init`, `qemu_init_exec_dir`, `os_setup_limits`);
- field access on `Object`, `ObjectClass`, `Property`, `MachineClass`;
- `hw/core/boards.h` and `system/memory.h` without the F3/F4/F6
  failures.

## Recursion map (fork @ `246b7af` + the `cursors.py:121` edit)

| Function | Kind | Evidence |
|---|---|---|
| `Namespace._fill_declarations` | graph DFS over AST + semantic edges; self-recursive at 4 sites | `cursors.py:1107-1306`; `:1164`, `:1177`, `:1194`, `:1249` |
| `block()` <-> `Struct/Union/Typedef.lines` | mutual recursion through lazy generators; structural | `:57-210`, `:901-928`, `:740-762`, `:830-833` |
| `specialize()` | eager constructor recursion over nested records/params | `:29-54`, `:860-880`, `:717-728` |
| `associated_types` / `unsupported` | recursive over children; `associated_types` is dead (`:1367`), `unsupported` is live | `:310-357`, `:381-404`, `:545-564` |
| `utils.full_type_repr` | structural over the type tree | `utils.py:518-594` |
| `utils.get_underlying_type` | accidental single-child tail recursion | `utils.py:630-666` |
| `utils.find_namespaces` | recursive over namespaces; depth 0 for C | `utils.py:23-71` |
| already loops | `walk_pointer`, `containing_space`, `resolve_typename_type`, `is_alias_unsupported` | `:268-280`, `:74-93`, `:597-627`, `:248-262` |

`_fill_declarations` state: `processed_nodes` keyed by
`int(hash(cursor))` (`:1112-1117`); insertion order of
`self.forward_declarations` and `self.project_imports` is the output
order; `spec.force_forward` is mutated on dict-key objects (`:1139`,
`:1236`, `:1258`, `:1265-1266`, `:1284`, `:1300`). Termination is the
processed set or a leaf; a hash collision silently drops a node.
Measured: max depth 4-5, 714-2409 visits, 327-510 duplicate skips
(`object.h`, `memory.h`, `target/arm/cpu.h`). `RecursionError` is not
the practical problem; coupled ordering and implicit state are.

The history runs loop -> recursion, not the reverse: upstream
`5dd21c2` had `_get_all_assoc` (an explicit-stack loop,
`cursors.py:999-1027`); `f7fe9b4` added a loop named
`_fill_declarations`; `558e314` removed `_get_all_assoc` but its call
remains at `_pxdgen.py:258`; `69ada14` renamed the loop to
`_fill_declarations2` and introduced today's recursive
`_fill_declarations`. The loop's call is commented out at `:988-989`;
the dead loop at `:1311-1401` is not recursion-free
(`specialize()` recurses in constructors and its LIFO stack visits
children in reverse order).

## Refactor plan

D10 signs the iterative worklist approach; the stage details remain a
proposal. R0's goldens use the Meson-derived profile from U53, not the
historical recovered flags.

Visit item type: `Visit(cursor, parent, import_parent, depth)` or
`Finish(label, cursor, parent, import_parent, decl, utt_decl)`; push
children reversed. The visited check at pop time equals the recursive
call-time check because DFS completes child *k* before child *k+1* is
popped.

State owner: one `DeclCollector` per (TU, main_header) owns `seen`; an
ordered list of `Requirement(decl, mode)` with modes
`FORWARD_OPAQUE`, `FORWARD_TYPEDEF`, `STD_IMPORT`, `CIMPORT`, `DROP`;
and `children`. Namespace and `block()` read only. `Requirement.mode`
replaces the `force_forward` mutation.

Ordering: emit at exactly the points listed in the recursion map
(pre-order `Forward_Decl 0/3`; post-order `2/2.2` and `Imported 2`;
post-children `Forward_Decl 4`). Prove byte-identical output with an
event trace (label + declaration location), not only a pxd diff.

Cycles: key `seen` by Cursor (`hash` plus `clang_equalCursors`), not
an int; no cimport cycles exist today (only `STD_IMPORT`s). If a2
(transitive cimports) is ever chosen, build the module graph and
break cycles with an iterative SCC, forward-declaring inside an SCC.
Never forward-declare a declaration whose `get_definition()` is among
the children.

Errors: a typed per-file error (code, location) returned to the driver,
which exits non-zero. This changes behaviour, so it belongs behind a
flag at first (F8).

Test seams: `S1 parse_one(file) -> text` without a ProcessPool;
`S2 collect(tu, main_header, valid_headers) -> (children,
requirements, trace)`; `S3 classify(decl, decl_file, utt_decl,
utt_file, valid, main) -> (mode, label)` as a pure function;
`S4 render(namespace) -> text`.

Stages (behaviour-preserving first):

- **R0 (needs U7):** goldens + traces on the U6 headers and the
  synthetic header under both profiles; optional full qemu-old regen
  (`regen21`/`regen23`) as a broad net.
- **R1:** harness only: in-process path, worker init/fork context, fix
  `tests/run_tests.py` opts (`defines`, `nproc`) and the
  `cythonize test.pyx` typo; add the repeatable `--clang-arg`
  passthrough (D12) with the argparse traps as tests. Pinned by
  identical output.
- **R2:** mechanical trampoline: each
  `self._fill_declarations(...)` becomes `yield args`, driven by a
  generator stack; keep the int guard. Pinned identical + trace.
- **R3:** explicit `Visit`/`Finish` items and `DeclCollector`; delete
  `_fill_declarations2` and the dead `associated_types`. Pinned
  identical.
- **R4:** extract `classify()` from `:1179-1304` with one unit fixture
  per label (`Forward_Decl` 0/1.5/2/2.2/3/4, `Imported` 2/3,
  `Import` 1.5, `Skip` 1/2/3). Pinned identical. (Since U89 the
  `Imported` 2/3 and `Import` 1.5 rules for a parsed non-main header
  are gone with the main-only collector scope of D15; those labels
  name standard-library imports only, and `Skip` 2 a main-header
  record.)
- **R5:** `Requirement` records replace `force_forward`. Pinned
  identical.
- **R6:** Cursor-keyed `seen`; any diff on the corpus is a collision
  finding.
- **R7:** `get_underlying_type` and `find_namespaces` become loops.
  Leave `block()`/`lines` and `full_type_repr` recursive unless the
  user wants them converted; they are structural and bounded.

U8 fixes after the stages:

- **F1** `utt_decl.get_definition()` at `:1219`; fixture: two-file
  typedef/definition plus `qom/object.h` field probe.
- **F2** opaque typedef with no definition -> `ctypedef struct X: pass`
  instead of `# ctypedef X X` (`Monitor`). Done (`qemu:U82`, fork
  `a583732`, review fix `3e3b459`): the record is forwarded
  (`Forward_Decl 0.5`) and the comment stays after it, the shape the
  typedef-elsewhere path renders; a standard-library record keeps its
  import.
- **F3** scalar typedefs from valid headers under `-w`
  (`hwaddr`, `ram_addr_t`, `Int128`, `MemTxResult`); depends on the
  a1 implementation (settled 2026-12-07).
- **F4** no lexical-parent dotting for C tag names
  (`NVDIMMState`, `ArchCPU.struct`).
- **F5** anonymous records: `is_anonymous()` naming/hoisting; never
  `Type.spelling` `unnamed at <abs path>`.
- **F6** `__int128`/host-ABI mapping. Done for 128-bit integers
  (`qemu:U119`, fork `8d3c2fc`): a typedef whose underlying type is
  `__int128`/`unsigned __int128` (the builtin `__int128_t` behind
  `Int128`, or a header's own typedef) renders as `ctypedef long long`/
  `ctypedef unsigned long long`, the generated C still naming the
  typedef; the keyword without a typedef is rejected (commented out;
  K&R, `_Atomic` and `__typeof__` positions since `3a0eb16`). Mixed
  arithmetic with a 64-bit operand needs a cast to the 128-bit typedef
  (contract §7). `q_memory` cimports; other host-ABI types are
  unchanged.
- **F7** prototype-scope tags opaque, or the `-i` context documented;
  U53: `-i qemu/mem-reentrancy.h` is sufficient for `main-loop.h`, and
  `-icpu.h` is not needed. Done (`qemu:U87`, fork `a8c12f0`): a record
  with no definition, declared only outside the parsed headers and named
  by a main-header parameter, is forwarded opaque (`Forward_Decl 0.7`),
  so `MemReentrancyGuard` renders `ctypedef struct MemReentrancyGuard:
  pass`. `q_main_loop` and `s05_prototype_scope_tag` pass
  `cimport`/`stub`/`cc`; their F7 xfails are removed.
- **F8** rc on fatal diagnostics, stderr-only prints, makedirs race.
- **F9** remaining contract items (`G_GNUC_PRINTF` variadic, macros).
  The macro part is done. b2 (`qemu:U70`, fork `d4a5dcc`/`bcf8df1`, and
  `qemu:U74`, `66bc744`) emitted numeric literals only. It is superseded
  by D14 (`qemu:U83`, forks `79e0363` and `8d6a784`): every object-like
  constant macro is emitted as `const <canonical C type> NAME` without a
  value, with the type taken from a `__typeof__` probe (`constexpr` in
  C++). Function-like, empty, non-constant (including overflow),
  unsupported-type, wide-string, redefined, redeclared and probe-failed
  macros are dropped and reported. The fixtures are `s09`/`s14`, and the details
  are in `pxdgen-contract.md` b. The variadic and bitfield items
  (`s06`, `s08`) stay open.
- **N1** (U7, 2026-12-06): a forwarded pointer or function typedef
  drops the types it names (`qemu_irq`, `ObjectPropertyAccessor`, glib
  `GSourceFunc`); qdev, qdev-properties and chardev fail. U8 must fix
  it or fold it into F2/F3; the `s13` fixture reproduces it.
- **F10** (2026-12-07): C++ template parameter rendering.
  `TEMPLATE_TYPE_PARAMETER` has no `specialize()` branch, so the base
  `CCursor.lines()` raises `NotImplementedError`; the fork suite's two
  B1 tests (`tests/cplusplus.hpp`, `tests/gzip/include`) are the
  coverage. C++ only; fix after the C-first path, relevance under
  `qemu:U63` (`qemu:U67`).
- **B2** (2026-12-07) is not an F/N generator defect: the cxml test
  expects whitelist globs as parse roots and a top-level C
  `__init__.pxd`, neither of which the settled contract provides.
  Fixture fix only; no generator change (`qemu:U68`).

## Impact on U6/U7/U8

- **U6:** add the profile as a pinned input; re-attribute the Object
  self-shadow to libclang >= 22 TagType semantics; downgrade the
  relative-path claim; split the cimport failures by profile; add the
  two hand-edit cases as fixtures; scope the contract to the low-level
  layer.
- **U7:** the Meson-derived per-target profile (D10) on 23.1.7; the U6
  minimal and recovered profiles remain as historical comparison
  goldens. No 21 lane. Add synthetic cases: two-file
  typedef/definition; opaque typedef with no definition; scalar
  typedef in a whitelisted header; tag first declared inside a struct;
  prototype-scope tag. Add a trace-capture harness and a
  `-f defines` fixture.
- **U8:** R1-R7 first (iterative declaration collection), then
  F1/F2/F4/F5; F3 waits on the a1 implementation. Generated files are
  never hand-edited; the two 2025 hand edits become the regression that
  they are no longer needed.

## Open decisions

1. ~~**Canonical flag profile**~~ — resolved by D10: derive it from the
   QEMU Meson build per target (U53). The recovered `gen.sh` profile is
   the input to that derivation, not the target.
2. ~~**Toolchain**~~ — resolved by D10: 23.1.7 only; no 21 lane unless
   separately requested.
3. ~~**Structural recursion:**~~ resolved 2026-12-07: R7 converts
   only `get_underlying_type` and `find_namespaces`; `block()`/
   `lines()` and `full_type_repr` stay recursive as bounded structural
   renderers (`qemu:U59`).
4. ~~**Error/rc semantics (F8):**~~ resolved 2026-12-07: the
   exit-on-fatal change stays behind a flag at first.
5. ~~**U6 open choices:**~~ resolved by the contract (2026-12-07):
   a1, b2, f and g are settled; `c`/`d` are resolved by D11 and `e`
   by D10. F3 now depends on the a1 implementation, not a choice.
6. ~~**Compile class per tree and flag delivery**~~ — resolved by D12:
   a per-header class manifest and a repeatable `--clang-arg`.
7. ~~**U9 integration**~~ — resolved by D12: pass flags/headers through
   Meson; reuse or add a header/define collection behind an option. U9
   checks the existing sets first.

## Unknowns

- No libclang 18.1.3 on this host; the attribution rests on the 21
  regen (0 `# F:` differences on `boards`/`object`, and
  `qom/object` matches apart from glib).
- The original host's `config-host.h` (Xen, OpenGL, linux-aio,
  capstone enabled) is inferred from the output, not recorded.
- Original glib/pixman pkg-config output and whether `-pthread` was
  present is unknown.
- Cython 3.0.11 was used in 2025; the re-run used 3.3.2.
- The glib-2.0 tree comparison is inconclusive because of glib 2.88
  drift.
- The `clang_hashCursor` collision rate is not measured.

## References

- `.agents/knowledge/patterns/pxdgen-contract.md` — output contract.
- `.agents/knowledge/patterns/pxdgen-analysis.md` — baseline analysis.
- `.agents/knowledge/patterns/pyqemu-prototype.md` — prototype,
  generated trees, manual fixes.
- `.agents/decisions.md` — `qemu:D2`.
- `qemu-old/python/pyqemu/gen.sh`, `README.md:113-114`,
  `qemu/hw/boards.pxd`.
- `/tmp/opencode/u6b-probe/` — `regen21/`, `regen23/`, `m_*` matrices,
  `check.sh`, `gen_stub.py`, `norm*.sh`.