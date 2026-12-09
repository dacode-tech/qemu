# pxdgen analysis

Store node `qemu:U2`, which informs decision `qemu:D2` (bindings generator ownership).
Reference tree: `/media/2TB/mouse/qemu/pxdgen`. In this note, paths without a prefix are relative to that tree. Paths starting `/tmp/opencode/pxdgen/` are scratch copies made for this analysis.
"Read" means the claim comes from reading the code. "Ran" means a command was run and its output was seen. Anything else is marked *inferred*.

## Overview

- pxdgen is a pure-Python generator. It loads `libclang` through the `clang.cindex` ctypes bindings and parses each header as its own translation unit. It walks the cursor tree, maps each cursor to a small class hierarchy (`src/pxdgen/cursors.py`) and emits Cython `cdef extern from` text.
- Its "debugger surface" is therefore three layers:
  1. pxdgen's Python code;
  2. `clang/bindings/python/clang/cindex.py` (ctypes marshalling, enum decoding, null-cursor guards);
  3. the C entry points of `libclang.so`, which live in `clang/tools/libclang/{CIndex,CXType,CXCursor}.cpp`.
- Any wrong `.pxd` line is decided in one of those three places. pxdgen never runs a Clang AST matcher or touches the C++ API directly.
- Size (ran `wc -l`): `scripts/_pxdgen.py` 385 lines, `src/pxdgen/cursors.py` 1401, `src/pxdgen/utils/utils.py` 760, `constants.py` 139, `extensions.py` 43, `utils/tab_writer.py` 68. That is about 2.8k lines of Python. The rest of the 2.5 MB is the test fixtures and `.git`.
- Licence: GPL-3.0-or-later (`COPYING`, `setup.py:39`, file headers line 6: "version 3 … or any later"). QEMU is GPL-2.0-or-later, and part of the tree is GPLv2-only. pxdgen code therefore cannot be vendored into the QEMU tree as-is. Using it as an external build tool is a different case. The output is text derived from QEMU headers, not from pxdgen code. Whether that is acceptable for anything upstreamable is a **user decision**, and it matters for every `qemu:D2` option.
- State: the code is a prototype in the middle of a rewrite. The tests are broken by the fork (see Tests), debug `print()`s go to stdout, and one CLI flag crashes outright (`-f includerefs`). It has never been run on this host: there are no bindings here (see Commands run).

## Fork vs upstream

Ran `git log`, `git branch -a`, `git remote -v`, `git diff --stat`, `git blame`.

- Remotes: `origin = git@github.com:ya-mouse/earowley-pxdgen.git` and `upstream = https://github.com/earowley/pxdgen.git`.
  - Branches: `fixes` (checked out, HEAD `246b7af`, 2025-02-07 "Use forward decl instead of imports") and `main`.
  - `main`, `origin/main` and `5dd21c2` are the same commit: the last upstream commit, 2023-07-12, Eric Rowley.
  - Tags: `v1.0.0`, `v1.1.0`, `v1.1.1` = `f8cce80`. `5dd21c2` is one commit after v1.1.1 ("Import load_extensions after setting libclang path override").
- Local commits: 23 commits by Anton Burticica, 2025-01-19 to 2025-02-07, `910ff5e..246b7af`. Most are titled "WIP".
- `git diff --stat 5dd21c2 HEAD`: `_pxdgen.py` +/-284, `cursors.py` +/-587, `utils.py` +/-101, `constants.py` 15, `tests/run_tests.py` +2. Total 762 insertions, 227 deletions.
- Uncommitted change in the working tree: `cursors.py:121` comments out the `# F: name (hash) kind location` debug line that was being emitted into the pxd.
- Untracked file `a`: a `git filter-branch` script that rewrites the author email from a corporate address to `mouse@ya.ru`. It is history hygiene, not code.
- Untracked file `a.diff` (2025-01-21): an intermediate patch introducing `get_module_path_from_file` and a `search_paths` parameter.
  - It is superseded by HEAD. HEAD's `utils.py:417-448` adds the `'..'` guard (`:443`), and `get_import_string` gained a `default` parameter (`utils.py:451-452`).
  - It is not applied as-is and is not needed.

### What the fork changed (read)

| Area | Upstream 1.1.1 / `5dd21c2` | Fork HEAD |
|---|---|---|
| Driver | serial loop, one `Index` shared by all files | `ProcessPoolExecutor`, one `Index` per worker (`_pxdgen.py:164-183`, `:201-221`), `-j/--nproc` (`:378-381`) |
| CLI | `-o -p -r -w -x -I -L -v -f` | adds `-D` (`:352`), `-i` forced include (`:359`), `-P/--project-search-path` (`:366`, also added as `-I`, `:89-92`), `-j` |
| Header naming | `relpath(file, -p)`; pxd named after the basename | fewest-path-components match over `-P` + `-p` (`utils.py:417-448`); pxd tree mirrors the header tree; `-` becomes `_` (`_pxdgen.py:296-298`) |
| Declarations emitted | `_child_filter`: in recursive mode, decls from all or whitelisted headers | only decls located in `main_header` (`cursors.py:975`). `-r` no longer pulls in nested headers' decls; it only changes namespace discovery and import-vs-forward classification |
| Cross-header types | resolved through `cimport` lines (`_get_all_assoc`) | new DFS `_fill_declarations` (`cursors.py:1107-1306`) that mostly emits opaque forward declarations (`force_forward`, `pass` bodies) instead of cimports, per the HEAD commit title. `_fill_declarations2` (`:1311-1401`) is dead code |
| Hashing | `CCursor` in sets | `Cursor.__hash__` monkeypatch (`cursors.py:25-26`); `set` replaced by `dict.fromkeys` so order is insertion order (deterministic) |
| Enum/union typedef header | `ctypedef enum X:` / `ctypedef union X:` | `cdef enum X:` / `cdef union X:` (`cursors.py:713`, `:772`) |
| Fields | `type name` | Python keywords renamed: `_name "name"` (`utils.py:751-760`, `cursors.py:450-451`) |
| Globals | none | `VAR_DECL` emitted as `extern T name` (`cursors.py:436-437`) |
| Typedef | always emitted | self-typedef `typedef struct X X` becomes `# ctypedef X X` (`cursors.py:836-840`) |
| Constants | — | `size_t` and `ptrdiff_t` added to `STD_IMPORTS`; `UNEXPOSED_ATTR` added to `STRUCT_ATTR_KINDS`; raw-string regexes (`constants.py:23-27`, `:72`, `:97-98`) |
| C++ class detection | — | `is_cppclass` hard-wired to `False` for structs (`utils.py:164-165`, `# FIXME: should be True`) |
| Removed | — | `Namespace._get_all_assoc`, still called at `_pxdgen.py:258` |

## Pipeline (per stage)

1. **CLI and setup**, in `scripts/_pxdgen.py`.
   - `main()` (`:327-385`) builds the argparse parser and calls `PxdGen(opts).run()`.
   - There is no `if __name__ == "__main__"` guard and no module-level `main()` call (read: the file ends at `:385`; `grep __main__` returned rc=1). The supported entry point is the console script `pxdgen = _pxdgen:main` (`setup.py:31-36`). Run directly, `python3 scripts/_pxdgen.py --help` would import and exit silently even with bindings installed (*inferred*).
   - `PxdGen.__init__` (`:54-117`):
     - decides file mode or directory mode (`:60-65`);
     - in directory mode without `-o` it prompts interactively with `input()` (`:70-74`);
     - creates `-o` (`:76-77`) and calls `Config.set_library_path(-L)` (`:79-80`);
     - builds `clang_args` in fixed order: `-I…`, `-I` for each `-P`, `-include`, `-D`, `-x` (`:82-105`);
     - forces `nproc=1` when there is no `-o` (`:113-114`);
     - calls `load_extensions()` (`:116-117`).
2. **Header set**, in `run()` (`:119-160`).
   - `-r` combined with `-f includerefs` exits (`:125-126`).
   - A file is used as given. A directory is globbed with `**/*.h` and `**/*.hpp` (`:134-136`).
   - `valid_headers` starts as that set and is extended by the `-w` globs only when `-r` is set (`:149-151`).
   - `-f defines` turns on `PARSE_DETAILED_PROCESSING_RECORD` (`:157`).
   - `search_paths = sorted(set(-P + [relpath]), reverse=True)` (`:159-160`).
3. **Fan-out**: `ProcessPoolExecutor(max_workers=nproc)` submits the bound method `self._parse_file_write_direct` once per header (`:164-168`).
   - Results are merged as sets of `__init__.pxd` lines (`:170-179`).
   - Any `Exception` from a worker is printed and logged (`:180-183`), and the run continues.
   - `__init__.pxd` files are written only for non-empty (C++) namespaces, sorted (`:186-199`).
   - `main()` never returns non-zero for per-file failures.
4. **Parse**, in `_parse_file_write_direct` (`:201-232`).
   - `Index.create()` (`:212`), then `index.parse(file, clang_args, options=parse_opts)` (`:221`). One TU per header. There is no `.c` context and no compile_commands.
   - Diagnostics: severity ≥ 3 is logged, and with `-f safe` the worker calls `os._exit(1)` (`:225-230`). Warnings are logged only with `-v`.
5. **Namespace discovery**: `utils.find_namespaces` (`utils.py:23-71`) recurses over `NAMESPACE` and `is_cppclass` cursors. The C top level is `namespaces[''] = [tu.cursor]` (`_pxdgen.py:237`). For C this is always just `''`.
6. **Namespace model**: `Namespace.__init__` (`cursors.py:947-989`).
   - Children are the TU's direct children that pass `_child_filter` (`:1080-1096`) and whose file equals `main_header` (`:975`). `_child_filter` drops private members, extra (shadowing forward) decls, unspecialisable kinds and file-less cursors.
   - Each child then runs through `_fill_declarations` (`:1107-1306`), a recursive DFS over every descendant except `COMPOUND_STMT` and `PAREN_EXPR` (`:1154`).
     - Its cycle guard is the set of `hash(cursor)` values (`:1112-1117`), i.e. `clang_hashCursor`.
     - It classifies referenced types (`TYPE_REF`, `TEMPLATE_REF`, and named records under a typedef) into `project_imports` (only `STD_IMPORTS` names in practice) or `forward_declarations` with `force_forward=True`. Branches are labelled `Forward_Decl 0/1.5/2/2.2/3/4` and `Imported 2/3` in the debug strings.
     - Debug output is hard-wired off (`debug = False`, `:978`, `:1109`), but `:1227` prints unconditionally.
7. **Specialisation**: `specialize()` (`cursors.py:29-54`) maps each cursor to one class.

   | Cursor kinds | Class |
   |---|---|
   | `PARM_DECL`, `VAR_DECL`, `FIELD_DECL` | `DataType` (`:370-476`) |
   | constructor | `Constructor` (`:628-651`) |
   | `FUNCTION_DECL`, `FUNCTION_TEMPLATE`, `CXX_METHOD` | `Function` (`:510-625`) |
   | `ENUM_DECL` | `Enumeration` (`:654-713`) |
   | `UNION_DECL` | `Union` (`:716-772`) |
   | `TYPEDEF_DECL`, `TYPE_ALIAS_DECL` | `Typedef` (`:775-841`) |
   | `STRUCT_DECL`, `CLASS_DECL`, `CLASS_TEMPLATE` | `Struct` (`:844-943`) |
   | `MACRO_DEFINITION` | `Macro` (`:479-507`) |
   | anything else | `CCursor`, filtered out |

   - `CCursor.__hash__` is the Python hash of `"<namespace>::<spelling>"` (`:217`, `:229-230`).
   - `__eq__` uses clang cursor equality, and also accepts a raw `clang.cindex.Cursor` (`:222-227`).
   - So dictionary membership is "same address string and same clang cursor".
8. **Type rendering**, in `utils.py`.
   - `full_type_repr` (`:518-594`) recurses through function pointers (`walk_pointer` `:268-280`, `get_function_pointer_*` `:294-313`), pointers, references and arrays. Template arguments are expanded only for `ELABORATED`/`UNEXPOSED` types whose declaration is a class or struct (`:531-582`).
   - Leaves go through `finalize`: `bool`/`_Bool` become `bint`; `NO_DECL_FOUND` returns the type spelling; otherwise `get_relative_type_name` (`:366-414`) applies `REPLACED_IMPORTS`, `STD_IMPORTS` aliasing (`size_t` becomes `size_t`, `std::x` becomes `std_x`) and namespace/class dotting.
   - `get_underlying_type` (`:630-666`) strips pointers, references and arrays into a suffix token.
   - `convert_dialect` (`:725-749`) is string-level: `<>` become `[]`, `throw(...)` becomes `except +`, `noexcept`, `restrict `, `volatile ` and `typename ` are dropped, `::` becomes `.`.
9. **Block emission**: `block()` (`cursors.py:57-210`) is the single layout engine for namespaces (`restrict=False`) and structs/unions (`restrict=True`). Order:
   1. header, for a namespace;
   2. anonymous child types, named `pxdgen_anon_<block>_<i>`;
   3. forward declarations;
   4. header, for a struct or union;
   5. children in traversal order, with anonymous-typedef folding (`:164-198`) and `@staticmethod` (`:202-203`);
   6. `pass` if nothing was counted (`:209-210`).
   - `Namespace.cython_header` (`:1031-1044`) produces `cdef extern from "<rel path>"`, with an optional `namespace "A::B"`; `-f sys` adds `<…>`.
10. **Write**, in `_pxdgen.py`.
    - `TabWriter` (`utils/tab_writer.py:22-68`) is an indenting `StringIO`.
    - stdout mode prints imports, an optional forward block, then the body (`:281-292`).
    - File mode writes `<-o>/<namespace path>/<header rel path with .pxd and - replaced by _>` (`:296-313`). It records `from <dotted path> cimport *` for the `__init__.pxd` aggregator (`:318-322`).
    - Header-to-module resolution goes through `get_module_path_from_file` (`utils.py:417-448`). A header that cannot be resolved is skipped with a warning (`_pxdgen.py:268-273`).

## clang.cindex surface and version coupling

API used (read; enum names checked against `cindex.py` at `llvmorg-23.1.7`, see Commands run):

- **Library and config**:
  - `Config.set_library_path` (`_pxdgen.py:80`);
  - `clang.cindex.conf.lib` raw ctypes handle (`extensions.py:23`);
  - `LibclangError` (`_pxdgen.py:213`).
- **Index and TU**:
  - `Index.create()`, `Index.parse(path, args, options=)`, `TranslationUnit.PARSE_DETAILED_PROCESSING_RECORD`;
  - `tu.diagnostics` (`.severity`, `.location`, `.spelling`), `tu.cursor`;
  - `Type.translation_unit` (`utils.py:605`).
- **Cursor**:
  - identity and position: `kind`, `spelling`, `displayname`, `location.file.name`, `lexical_parent`, `hash`, `__eq__`;
  - navigation: `get_children()`, `get_definition()`, `referenced`;
  - types: `type`, `result_type`, `underlying_typedef_type`;
  - flags: `enum_value`, `is_definition()`, `is_anonymous()`, `is_static_method()`, `storage_class`, `access_specifier`;
  - tokens: `get_tokens()` returning `Token.spelling`, used for macros (`cursors.py:491`) and the variadic test (`utils.py:325`).
- **Type**: `kind`, `spelling`, `get_declaration()`, `get_pointee()`, `get_result()`, `argument_types()`, `get_array_element_type()`, `get_array_size()`, `get_size()`, `get_num_template_arguments()`, `get_template_argument_type(i)`.
- **Enums**:
  - `CursorKind`: 44 distinct `CursorKind`/`TypeKind`/`AccessSpecifier`/`StorageClass` names in total, all present in 23.1.7;
  - `TypeKind`: `POINTER`, `LVALUEREFERENCE`, `RVALUEREFERENCE`, `CONSTANTARRAY`, `INCOMPLETEARRAY`, `VARIABLEARRAY`, `FUNCTIONPROTO`, `BLOCKPOINTER`, `ELABORATED`, `UNEXPOSED`;
  - `AccessSpecifier.PUBLIC/PRIVATE`, `StorageClass.STATIC`.
- **Raw libclang symbols** monkeypatched in as methods: `clang_Cursor_isInlineNamespace` becomes `Cursor.is_inline_namespace`, and `clang_Cursor_isMacroFunctionLike` becomes `Cursor.is_macro_function` (`extensions.py:26-43`).
  - Neither appears in `cindex.py` 21.1.8 or 23.1.7 (grep).
  - Both are exported by the system `libclang-21.so.1` as `@@LLVM_13` (ran `nm -D`).
- **Not used**, though available: `Type.is_function_variadic()`, `Cursor.is_bitfield()`/`get_bitfield_width()`, `raw_comment`/`brief_comment`, `pretty_printed`, `TranslationUnit.get_includes()`, `CompilationDatabase`, `Config.get_clang_version()` (new in 23).

### Version-sensitive assumptions

1. **`Cursor.__hash__` monkeypatch** (`cursors.py:25-26`). Old bindings defined `__eq__` without `__hash__`.
   - 21.1.8 (`cindex.py:1609`) and 23.1.7 (`:1669`) both define `__hash__` as `self.hash`, guarded by `cursor_null_guard`.
   - The patch is now redundant and removes the null-guard. Harmless, but delete it or make it conditional.
2. **The extension functions** rely on symbols that cindex does not wrap. They are stable C ABI (LLVM_13 version tag). *Likely fine on 23*, but they must be re-registered in every worker process (see item 9).
3. **`TypeKind.ELABORATED`** in `full_type_repr`'s expandable set (`utils.py:531-534`).
   - Since Clang 22 the bindings never report `ELABORATED`. Release notes: "TypeKind ELABORATED is not used anymore … expect the former underlying type".
   - Clang 21 still produces `ElaboratedType` (ran an AST dump: `TypedefDecl E 'enum E':'E'` with child `ElaboratedType … sugar`).
   - Effect on 22/23: template-argument expansion only fires for `UNEXPOSED` types. C++ template specialisations exposed as `RECORD` lose their `[args]` (*inferred*; C is mostly unaffected).
   - Type spellings may also change: the decl-spelling paths are safe, the `type.spelling` paths are at risk.
4. **String matching on Clang's type printer**: `"bool"`/`"_Bool"` (`utils.py:543-546`), `"void"` (`utils.py:182`), `"typename "` and `decltype(` (`:243`), `"__builtin_va_list"` (`cursors.py:809`), `operator""` (`:596`).
   - Any printer change is a silent output change. Pin the version.
5. **Clang 23 `CXType_PredefinedSugar`** (`TypeKind.PREDEFINEDSUGAR = 182`, `cindex.py:2656` at 23.1.7) for `__size_t`, `__ptrdiff_t` and `__signed_size_t`. Release note: these "are no longer exposed as CXType_Unexposed".
   - `typedef __SIZE_TYPE__ x;` now reaches `finalize` as `NO_DECL_FOUND` with spelling `__size_t`, which Cython does not know.
   - On 21 the same typedef's underlying type is `BuiltinType 'unsigned long'` (ran).
   - QEMU's own fields use the `size_t` typedef and go through `STD_IMPORTS`, so the risk is limited to direct `__SIZE_TYPE__` users and to recursive/whitelisted libc headers. *Likely breaks in places; needs a fixture.*
6. **Enum decoding is strict**: `BaseEnumeration(Enum)`, `from_id = cls(id)` (`cindex.py:637-648` at 23.1.7; also an `Enum` base at 21.1.8 `:629`).
   - Older bindings against a newer `libclang` raise `ValueError` on any new kind id, for example `PREDEFINEDSUGAR` 182.
   - Newer bindings against an older library fail at load, because `Config.compatibility_check=True` registers every function in `functionList` (`cindex.py:4564-4618`).
   - **The bindings must come from exactly the same tag as `libclang.so`.**
7. **Null cursors**: since about 19, cindex maps null cursors to `None` and guards methods (`cursor_null_guard`, `cindex.py:1624-1636`); 22 extended this to `Token.cursor`.
   - `cursors.py:1193` does `specialize(cursor.referenced)` without a `None` check, which gives an `AttributeError` if `referenced` is null (*inferred*).
   - `Type.get_declaration()` still returns a `NO_DECL_FOUND` cursor, not `None` (`cindex.py:2876-2882`), and the code relies on that (`utils.py:550`, `cursors.py:1229`).
8. **`underlying_typedef_type` on non-typedef decls** (`cursors.py:1218`). Under 23 this asserts only `kind.is_declaration()` (`cindex.py:2104-2113`) and returns an invalid type. The code then relies on `get_declaration()` giving `NO_DECL_FOUND`. It works today, but by accident.
9. **Python runtime coupling**:
   - **Python ≥ 3.12 is required.** `cursors.py:1320`, `1324`, `1328`, `1338`, `1348`, `1366`, `1380`, `1384`, `1390`, `1393`, `1400` reuse the same quote inside f-strings (PEP 701), which is a `SyntaxError` on 3.11 and older. `setup.py:47` still claims `~=3.6`. `__pycache__/*.cpython-312.pyc` shows the author ran 3.12.
   - **Python 3.14 changes the default start method on Linux to `forkserver`** (ran: host is 3.14.4 and `get_start_method()` prints `forkserver`).
     - Workers will **not** inherit `load_extensions()` (`_pxdgen.py:116-117`) or `Config.set_library_path` (`:80`). Both run only in the parent's `__init__`.
     - Expected result: every worker hits `AttributeError: 'Cursor' object has no attribute 'is_inline_namespace'` on the first `get_cursor_location` (`utils.py:105`, reached from `CCursor.__init__`). Or a libclang load failure when `-L` is used. Each failure is logged per file and the exit status is 0.
     - *Inferred, not run.* Mitigations, for the refactor to decide: a `fork` context, initialising inside the worker, or `LIBCLANG_LIBRARY_PATH`/`LIBCLANG_LIBRARY_FILE`, which cindex reads since 22 (`cindex.py:4562-4563`).

## Output contract

Read from the code; no output was generated on this host.

- **One `.pxd` per input header**, mirroring the header path relative to the best `-P`/`-p` match. C has no `__init__.pxd` (`_pxdgen.py:188-190`).
- **File layout**:
  - cimport lines, in insertion order and deliberately unsorted (`_pxdgen.py:284-285`, `:305`);
  - a blank line;
  - the forward-declaration block if `-f includerefs` was given (currently crashes);
  - `cdef extern from "rel/path.h":`;
  - an indented body.
- **Body order**: anonymous types, forward declarations, then declarations in libclang traversal order (source order of `main_header`). The order is deterministic for a fixed libclang, flags and header tree.
- **Naming**:
  - Anonymous nested types are named `pxdgen_anon_<blockname>_<i>`. The namespace block name is `toplevel` (`cursors.py:114`, `:162`, `:1020`). These names do not exist in C. Fine for field access, but they break any Cython code that names the type (*inferred*).
  - Python-keyword field names become `_kw "kw"` (`utils.py:751-760`).
  - Function parameters are emitted by type only; names are dropped (`cursors.py:617-620`).
  - `std`/libc types are imported as aliases (`from libc.stdint cimport uint32_t as uint32_t`, `cursors.py:1062`).
- **Typedefs**:
  - general form `ctypedef <type> <name>`;
  - an anonymous struct, union or enum under a typedef is folded into `ctypedef struct Name:`. Enums and unions get `cdef enum Name:` or `cdef union Name:` instead (fork change, `cursors.py:713`, `:772`).
  - `typedef struct X X` becomes `# ctypedef X X` (`:836-840`);
  - function-pointer and function-prototype typedefs are handled (`:818-825`);
  - `__builtin_va_list` becomes `void*` (`:809-811`).
- **Structs**:
  - forward or opaque: `ctypedef struct X:` plus `pass`. The `ctypedef` form is used even when C only has the tag `struct X`. That matches QEMU's `qemu/typedefs.h` idiom, but is wrong in general.
  - `cppclass` is never chosen for a C struct (`utils.py:164-165`).
  - Private members are skipped.
- **Enums**: `NAME = <enum_value>` (`cursors.py:689-696`).
  - A non-definition enum that is not marked forward emits a header with **no body** (`:677-678`). That is invalid Cython (*inferred*).
- **Bitfields**: the width is dropped and the field is emitted as a plain member, because `is_bitfield` is unused. Acceptable for `extern` layout, but the generated text does not say a field is a bitfield.
- **C11 anonymous members** (`union { int a; float b; };` inside a struct):
  - the anonymous record is declared as a type, but its members are not hoisted into the parent;
  - the implicit unnamed `FIELD_DECL` is dropped (`cursors.py:877`);
  - so `s.a` is inaccessible from Cython (*inferred*). QEMU uses this pattern heavily.
- **Globals**: `extern T name` (`cursors.py:436-437`). Whether Cython accepts `extern` inside a `cdef extern` block has not been verified.
- **Functions**:
  - default-argument overloads exist only for C++ (`:598-609`).
  - Variadic detection is token-based (`utils.py:316-331`): it looks at the token before the last `)`. A trailing attribute macro such as `G_GNUC_PRINTF(1, 2)` hides the `...`, so printf-like QEMU functions lose their variadic marker (*inferred*; `Type.is_function_variadic()` exists and is not used).
  - `static inline` functions are emitted like ordinary prototypes; there is no storage-class filter.
- **Macros**: only with `-f defines`, which turns on the detailed processing record.
  - Integers become `const long N = …`, hex becomes `const unsigned long N = …` with the `u`/`U` suffix kept, floats become `const double N = …`.
  - Anything else becomes `const int N` with no value. Function-like macros become `const int NAME(...)` (`cursors.py:490-507`).
  - None of these forms is validated against Cython.
  - (Pre-fix state. Since `qemu:U70`, fork `bcf8df1`, the non-numeric
    and function-like macros are dropped and reported on stderr; see
    `pxdgen-contract.md` b.)
- **Comments**: no doc comments and no source locations.
  - The only comments are `#  ` prefixes on unsupported declarations: block pointers, `typename`, `decltype`, unsupported operators (`cursors.py:417-418`, `:593-603`, `:812-813`).
  - The location-tagging debug lines are commented out (`cursors.py:121`, `:841`).
- **Deliberately skipped**:
  - declarations not located in `main_header`;
  - cursor kinds without a class: static asserts, `UNEXPOSED_DECL`, inclusion directives, macro instantiations;
  - file-less cursors and private members.
- **Includes**: there is no transitive `cdef extern`. Cross-header types become opaque forward declarations, and cimports are used only for `STD_IMPORTS` names (`cursors.py:1226-1290`).
  - Consequence (*inferred*): the same QEMU type, e.g. `Object`, is re-declared as a separate opaque `ctypedef struct Object: pass` in every pxd that uses it. Cython treats these as distinct types across modules.
  - This is the fork's explicit trade-off ("Use forward decl instead of imports"), and it is a design fork for `qemu:D2`.
- **Header path heuristic** (`utils.py:430-444`): a string-prefix match plus fewest path components.
  - A sibling search path can produce a shorter `../x.h` candidate that wins and is then rejected by `:443`, so the header is skipped.
  - Two headers with the same relative path under different `-P` roots write the same output file, and parallel workers race on it (*inferred*).
- **stdout pollution**: the `DeclCollector` debug trace (including `Skip in_imports`) is gated behind `-v` since F8a (fork `5879c1d`). The residual unconditional `print()` calls outside the collector are fixed by `qemu:U66` (fork `003c1be`): `find_namespaces` prints its `Namespace: NAME` dump only under `-v`, the three `get_import_string` import-resolution warnings and the `_child_filter` `SKIP attr error` go to stderr, and the `_child_filter` diagnostic no longer re-raises the `AttributeError` it reports.

## Tests and fixtures

- `tests/run_tests.py`: `unittest`. Each test builds an `argparse.Namespace`, runs `PxdGen(opts).run()`, then `cythonize`s a stub that cimports a few names (`:20-36`). Only the cythonize return code is asserted; there is no golden-output comparison.
- **Broken by the fork** (read):
  - The `opts` namespace lacks `defines` and `nproc` (`:43-56`), so the run fails with `AttributeError` at `_pxdgen.py:99`, and at `:164` for `nproc` when `-o` is set.
  - `cythonize()` writes `unittest.pyx` but runs `cythonize test.pyx` (`:30-32`). This bug predates the fork, so the Cython check never actually tested the generated output.
- **Fixtures**:
  - `tests/cplusplus.hpp` (128 lines, C++);
  - `tests/gzip/include/gzip/*.hpp` (C++);
  - `tests/cxml/**.h` (C, recursive and whitelist mode, `:82-92`);
  - `test_openssl` and `test_eigen` reference `./openssl` and `./eigen`, **which are absent**.
  - Only `cxml` exercises C, which is what QEMU needs.
- `tests/configuration.ini`: `[Clang] include=` and `library=` are empty. At v1.1.1 `include` pointed to Homebrew LLVM **14.0.6**'s builtin include directory, which is the upstream target version.
- `tests/debug.py` (interactive): run as `python -i tests/debug.py <header>`.
  - It parses with `-I dirname -I .` and the detailed record, and falls back to `-x c++`.
  - It exposes `tu`, `cur`, `find("A.B")` and `dump(cursor)` (`:10-44`), then loads the pxdgen modules and extensions (`:65-69`).
  - It does **not** take pxdgen's `-D`/`-include`/`-P` flags, so for QEMU headers it parses a different TU from the one the generator sees.
- How to run once the bindings exist (not run): `cd tests && PYTHONPATH=../src:../scripts python3 run_tests.py`. This requires `clang` bindings, `colorama` and `cython`; on Python 3.14 it is also subject to the forkserver issue.
- Missing: a C regression corpus; QEMU header fixtures with recorded flags; golden `.pxd` diffs; a Cython compile and link check of the generated output; a per-construct unit test for each `_fill_declarations` branch.

## Defects and workarounds

Found by searching for `TODO|FIXME|HACK|WORKAROUND|XXX`, which gives only `cursors.py:25` and `utils.py:164`; the rest is from reading the code.

| Sev | Where | Defect |
|---|---|---|
| high | `_pxdgen.py:258` | `-f includerefs` calls the removed `Namespace._get_all_assoc`, giving `AttributeError` |
| high | `_pxdgen.py:164`, `:116-117`, `:80` | process pool and per-process state: extensions and `-L` are lost under forkserver/spawn (Python 3.14 default) |
| high | `_pxdgen.py:180-183`, `:230`, `main()` | per-file failures (including `os._exit(1)` with `-f safe`, which surfaces as `BrokenProcessPool`) are logged and the exit status is still 0; not usable as a build step |
| high | `utils.py:506`, `:514` | `importee_file` is unbound when the namespaces differ (C++ path): `UnboundLocalError` |
| high | `_pxdgen.py:213-217` | `msg` is used before assignment in the libclang-load error path |
| high | `cursors.py:975` vs upstream `_child_filter` | `-r` no longer emits declarations from nested headers; the README is out of date |
| med | `cursors.py:877`, `block()` | C11 anonymous struct/union members are not hoisted |
| med | `utils.py:316-331` | variadic detection defeated by trailing attribute macros |
| med | `cursors.py:677-678` | a non-definition, non-forward enum emits a header with no body |
| med | `cursors.py:713`, `:772` | `cdef enum/union Name` for typedef'd anonymous types: C has no tag `Name` (*inferred* C compile error in generated code) |
| med | `cursors.py:1112` | the cycle guard keys on `clang_hashCursor` alone. The hash is pointer-based and varies run to run, so a collision drops a node non-deterministically |
| med | `cursors.py:1107` | Python recursion over the whole AST except compound statements: deep initialisers can raise `RecursionError`, caught per file |
| med | `utils.py:59`, `:488-498`, `cursors.py:1025` | fixed by `qemu:U66` (fork `003c1be`): the `find_namespaces` dump only under `-v`; the import-resolution warnings and the `_child_filter` `SKIP attr error` on stderr, the latter no longer re-raising; the collector trace is `-v`-gated since F8a |
| med | `cursors.py:1193` | `cursor.referenced` may be `None` |
| med | `utils.py:164-165` | `is_cppclass` forced to `False` for structs (`FIXME`) |
| low | `cursors.py:25-26` | `__hash__` monkeypatch redundant on ≥21; drops the null-guard |
| low | `cursors.py:1311-1401` | dead `_fill_declarations2` |
| low | `_pxdgen.py:298` | `-` replaced by `_` across the whole relative path, including directories |
| low | `_pxdgen.py:70-74` | interactive `input()` in directory mode without `-o`; hangs in CI |
| low | argparse | clang flags are not passed through raw; anything outside `-I/-D/-i/-x` cannot be given, and `pkg-config` output with other flags misparses (*inferred*) |
| low | `setup.py:47`, `requirements.txt` | `python_requires ~=3.6` is wrong (needs 3.12+); `clang` is unpinned, and the PyPI `clang` version need not match `libclang` |

Manual-fix workarounds: pxdgen contains none. The prototype hand-fixes generated trees after the fact; the pyqemu skill says `qemu-old/python/pyqemu/{qemu,qemu-prev,ffi,ffi-prev}` are "partly hand-fixed". The generation commands are at `/media/2TB/mouse/qemu/qemu-old/python/pyqemu/README.md:41-90`. Main flags there:

- `-x c -r -v -o qemu -p ../..`
- `-P ../.. -P ../../build -P ../../include`
- `-ipthread.h`, plus `-i` for each header listed in `rust/wrapper.h`
- `-w '../../include/**' -w '../../build/**' -w '../../trace/**'`
- the target `-D`s, including `CONFIG_TARGET` and `CONFIG_DEVICES` for `arm-softmmu`

The `-i` list taken from `rust/wrapper.h` means the TU context is borrowed from QEMU's Rust bindgen setup.

## Debugging generated code

What tracing a bad pxd line implies, per the user requirement.

**Toolchain:**
- One LLVM build provides `clang`, `libclang.so`, the resource dir `lib/clang/<N>/include` and `bindings/python/clang/cindex.py`, all from the **same tag**. Assert this at startup with `Config.get_clang_version()` (23+) or `clang_getClangVersion`.
- System `libclang-21.so.1` is `stripped` (ran `file`). Stepping into libclang needs a separate build configured with `-DLLVM_ENABLE_ASSERTIONS=ON -DCMAKE_BUILD_TYPE=RelWithDebInfo` (or Debug) and `-DLLVM_ENABLE_PROJECTS=clang`. Only the `libclang` and `clang` targets are needed.
- Load that library explicitly with `Config.set_library_file`/`LIBCLANG_LIBRARY_FILE`, so the Python side cannot silently pick up the system one.
- A python3-dbg build (or gdb's Python extensions) for `py-bt` when the process is stopped inside libclang.

**Workflow:**
1. Reproduce **in-process, single-threaded**. `-j 1` still forks a `ProcessPoolExecutor` worker, which `pdb` cannot follow.
   - A debugging driver should call `PxdGen(opts)._parse_file_write_direct(file, valid_headers, parse_opts, search_paths)` directly, after `load_extensions()`.
   - Once in-process, `python -m pdb` or `gdb --args python3 driver.py` works.
2. Dump the same TU with the generator's exact flags:
   - `clang -x c -fsyntax-only <-I…> <-include …> <-D…> -Xclang -ast-dump -Xclang -ast-dump-filter=<Name> hdr.h`
   - `-Xclang -ast-dump=json` for machine diffing;
   - `clang -E -dM …` for macro values;
   - `clang -H …` for the include tree.
3. Map the AST to cursors: `tests/debug.py`'s `find`/`dump`, extended to take the generator's `clang_args`. Log `cursor.kind`, `cursor.location`, `cursor.type.kind`, `type.spelling`, `get_declaration().kind` and `hash`. The hard-coded `debug = False` switches at `cursors.py:978` and `:1109` already print the `_fill_declarations` decision labels (`Forward_Decl 2.2`, `Imported 3`, …).
4. Map the pxd line back to a cursor: today there is no provenance. Re-enable the location-tag lines (`cursors.py:121`, `:841`) behind a flag, or emit `# <file>:<line> <kind>` comments per declaration in a debug mode.
   - Then the chain is: bad line, then location, then `ast-dump-filter`, then the pxdgen branch, then the cindex call.
5. Stepping into libclang: break in gdb on the C entry point behind the Python call.

   | Python call | libclang entry point |
   |---|---|
   | `get_children` | `clang_visitChildren` |
   | `get_declaration` | `clang_getTypeDeclaration` |
   | `underlying_typedef_type` | `clang_getTypedefDeclUnderlyingType` |
   | `get_definition` | `clang_getCursorDefinition` |
   | `Type.spelling` | `clang_getTypeSpelling` |
   | `get_tokens` | `clang_tokenize` |
   | `hash` | `clang_hashCursor` |
   | `is_macro_function` | `clang_Cursor_isMacroFunctionLike` |

   Sources: `clang/tools/libclang/CIndex.cpp`, `CXType.cpp`, `CXCursor.cpp`. Python side: `clang/bindings/python/clang/cindex.py`, where the ctypes signatures, `from_result` null mapping and enum decoding live.
6. Determinism for bisecting:
   - pin the libclang tag, the flag list and the QEMU build tree (generated `config-host.h`, `qapi/`, `trace/` headers come from a configured build);
   - keep `PYTHONHASHSEED` fixed. Output order does not depend on it, because dicts are insertion-ordered, but it removes one variable.
   - Note that `clang_hashCursor` values vary per run, which matters for item `cursors.py:1112`.

**Implication**: a version bump of LLVM is a re-baselining event. It needs a golden-diff fixture set before and after. Without one, a printer or AST change (`ELABORATED` in 22, `PredefinedSugar` in 23) shows up as silent output drift, not as an error.

## LLVM 23 readiness

Installed on 2026-12-05 as store task `qemu:U50`; see "Install and smoke test" below. The readiness claims that follow are from reading 23.1.7's `cindex.py` and release notes; the smoke test only exercises a small C header.

- **Likely to work**:
  - every enum name used (44/44 present in 23.1.7's `cindex.py`);
  - `Index.parse`, diagnostics, cursor/type methods, `get_tokens`;
  - the raw symbols used by `extensions.py` (exported since LLVM_13; seen in the 21 `.so` and assumed unchanged);
  - `Cursor.__hash__` exists natively.
- **Likely to change output**:
  - no `ELABORATED` (since 22): C++ template expansion in `full_type_repr`, and possibly `type.spelling` text;
  - `PREDEFINEDSUGAR` for `__size_t`/`__ptrdiff_t`: `ctypedef __size_t …`;
  - 22's anonymous-member `IndirectFieldDecl` handling is not expected to surface through libclang children (*unverified*).
- **Will break unless pinned**: bindings that do not match the library, through `ValueError` on unknown kind ids or `compatibility_check` load failures. Install `bindings/python` from the same 23.1.7 source tarball. Do not use PyPI `clang` or `libclang` unless the version is exactly 23.1.7.
- **Independent of LLVM, will break on this host**: Python 3.14's forkserver default (item 9). Python ≥3.12 is satisfied.
- **Verification plan**, for the refactor epic, not done here:
  1. a C fixture corpus covering anonymous members, bitfields, typedef'd anonymous enums and unions, function-pointer typedefs, `G_GNUC_PRINTF` variadics, `__SIZE_TYPE__` and macros;
  2. golden pxds generated with 21.1.8 and 23.1.7;
  3. `cython` compile and C compile of a stub that uses every declaration.

### Install and smoke test (2026-12-05)

- **Toolchain:** `/media/2TB/mouse/qemu/toolchains/llvm-23.1.7` (12G), from the official `llvmorg-23.1.7` release asset `LLVM-23.1.7-Linux-X64.tar.xz` (2,014,889,512 bytes, SHA256 `18d3b71c62d87d2593e10fb8043b2c7484f3467fd2628c0055ff4629bfe48d78`). The GitHub release body and `llvm.org/releases/23.1.7` (404 at fetch time) published no checksum; the origin is the HTTPS release asset and the hash is recorded here.
- **Python bindings:** from `llvm-project-23.1.7.src.tar.xz` (179,158,188 bytes, SHA256 `dad1251bcc0b96000c6dc68097b571b7de9794cb77c30c0adbd35d297de6923c`), path `clang/bindings/python/clang`, copied to `<toolchain>/python/clang`. PyPI `clang` (21.1.7) and `libclang` (18.1.1) do not match 23.1.7.
- **Runner:** `/media/2TB/mouse/qemu/toolchains/pxdgen-venv` (Python 3.14.4, colorama 0.4.6, Cython 3.3.2).
- **Verified:** `llvm-config --version` -> `23.1.7`; `clang.cindex` loaded `.../lib/libclang.so` and reported `clang version 23.1.7 (https://github.com/llvm/llvm-project 6532c21545b74e8dbc62183785d397da73e2442e)`; `Index.create()` succeeded.
- **Smoke test** (`/tmp/opencode/pxd-probe.h`: typedef, struct with bitfield, enum, function) through the fork's driver: with the **absolute** header path, `_pxdgen.main()` produced a 213-byte `pxd_probe.pxd` with the expected `ctypedef`/`cdef extern`/`cdef enum`/prototype. With a **relative** header path it produced a 0-byte file: `Namespace.__init__` compares `os.path.abspath(children.location.file.name) == self.main_header` (`pxdgen/src/pxdgen/cursors.py:975`), and `main_header` is not absolute. This is a real defect for `qemu:U8`; the CLI needs an absolute header path or a fix.
- **Python 3.14:** the pool must use the `fork` start method. The smoke run set `multiprocessing.set_start_method('fork', force=True)`; without it the worker loses `load_extensions()` and `Config.set_library_path`, as predicted in item 9.
- **Test suite:** still not run. It needs a harness `Namespace` fix (`defines`, `nproc`) and the `cythonize test.pyx` typo fixed first.

### Options for `qemu:D2`

The user decides; this section does not pick one.

| Option | What the code shows |
|---|---|
| Refactor the fork in place | Smallest step. The current state is mid-rewrite: dead code, crashing paths, no regression fixtures. Licence is GPLv3, so it stays external to QEMU. |
| Pin the current output for the prototype | Possible only by hand-fixing on top; the generator cannot run on this host yet. |
| Write a new Clang-based generator | Could reuse QEMU's `rust/wrapper.h` TU context. Must not copy GPLv3 code into a GPL-2.0-or-later deliverable. |

All three need the same fixture corpus and the same pinned-toolchain rule.

## Commands run

All commands ran on the host, in `/media/2TB/mouse/qemu/pxdgen` unless noted, with `PYTHONDONTWRITEBYTECODE=1` set for the Python runs.

- `python3 scripts/_pxdgen.py --help` → `File ".../scripts/_pxdgen.py", line 22, in <module> import clang.cindex` / `ModuleNotFoundError: No module named 'clang'`, rc=1.
- `PYTHONPATH=src python3 scripts/_pxdgen.py --help` → same error, rc=1.
- `PYTHONPATH=src:scripts python3 -c 'import _pxdgen,sys; sys.argv=["pxdgen","--help"]; _pxdgen.main()'` → same `ModuleNotFoundError` at `_pxdgen.py:22`, rc=1.
- `grep -n __main__ scripts/_pxdgen.py` → no match (rc=1).
- `python3 --version` → `Python 3.14.4`.
- `python3 -c 'import multiprocessing as m; print(m.get_start_method())'` → `forkserver`.
- `python3 -c 'import colorama'` and `import Cython` → `ModuleNotFoundError` for each.
- `clang --version` → `Ubuntu clang version 21.1.8 (6ubuntu1)`.
- `file -L /usr/lib/llvm-21/lib/libclang-21.so.1` → `… stripped`.
- `nm -D --defined-only /usr/lib/llvm-21/lib/libclang-21.so.1 | grep …` → `clang_Cursor_isInlineNamespace@@LLVM_13`, `clang_Cursor_isMacroFunctionLike@@LLVM_13`, `clang_hashCursor@@LLVM_13`, `clang_tokenize@@LLVM_13`, `clang_getTypedefDeclUnderlyingType@@LLVM_13`, `clang_Cursor_isBitField@@LLVM_13`, … (427 exported `clang_*` symbols in total).
- `python3 - <<EOF … ast.parse(...)` over every `.py` → "ast.parse OK on 3.14". The `feature_version=(3,11)` check did not flag PEP 701, so the claim that 3.12+ is required rests on reading the code.
- `git status`, `git log`, `git branch -a`, `git remote -v`, `git tag`, `git diff`, `git diff --stat 5dd21c2 HEAD`, `git blame` → results as cited above.
- `curl -sfL` of `clang/bindings/python/clang/cindex.py` at `llvmorg-23.1.7` (4696 lines), `llvmorg-21.1.8` (4417) and `llvmorg-14.0.6`, plus clang release notes at `llvmorg-22.1.0` (`ReleaseNotes.rst`) and `llvmorg-23.1.7` (`ReleaseNotes.md`). All saved under `/tmp/opencode/pxdgen/`; the cited line numbers are from those files.
- Loop checking every enum name used against `cindex-llvmorg-23.1.7.py` → `44 ok`, 0 missing.
- `clang -x c -fsyntax-only -Xclang -ast-dump /tmp/opencode/pxdgen/probe.h` → `TypedefDecl my_size_t 'unsigned long'` → `BuiltinType`; anonymous union as `RecordDecl … union definition` plus `IndirectFieldDecl`; bitfield `FieldDecl f 'unsigned int'` with `ConstantExpr … 3`; `TypedefDecl E 'enum E':'E'` → `ElaboratedType … sugar`.
- One exploratory `find / -name cindex.py` timed out after 120 s with no result.
- **Install (ran, U50):** downloaded the `llvmorg-23.1.7` binary and source assets; `sha256sum` → the two hashes above; `tar -xf`; `llvm-config --version` → `23.1.7`.
- **Bindings (ran):** `PYTHONPATH=<toolchain>/python <venv>/bin/python -c 'import clang.cindex; Config.set_library_path(...)'` → `lib: .../libclang.so`, `version: clang version 23.1.7 (...)`, `Index.create()` OK.
- **Smoke (ran):** `_pxdgen.main()` with `-L <toolchain>/lib -x c -j 1 -p /tmp/opencode -P /tmp/opencode -o /tmp/opencode/pxd-smoke2 /tmp/opencode/pxd-probe.h` → `[PxdGen].......Parsing /tmp/opencode/pxd-probe.h...`, 213-byte `pxd_probe.pxd`. The same command with the header relative (`pxd-probe.h`) → 0-byte file.

## Blocked

- The generator now runs with the 23.1.7 toolchain and the `fork` workaround (see above). The **test suite** still does not run: its `opts` namespace lacks `defines`/`nproc` and `cythonize` compiles the wrong file.
- Every output-contract claim above is from reading the code and is marked as such where it is inferred, not observed.
- LLVM 23.1.7 behaviour is now only partly observed (one small C smoke header). The C++/`ELABORATED`, `PREDEFINEDSUGAR`, anonymous-member and variadic claims remain inferred and need the fixture corpus.
- The Python 3.14 forkserver failure was reproduced as a design risk and worked around with `fork`; it is not yet fixed in the fork. The C11 anonymous-member loss, the variadic loss and the enum/union `cdef` header issue still need one-line fixtures.
