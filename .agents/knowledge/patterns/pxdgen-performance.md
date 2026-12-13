# pxdgen performance: hot paths, duplicate work, memory

Store: `qemu:U135` · Epic: E2 · Decisions: D30 (layout) · Status: measured 2026-12-13; ranking #1 implemented as `qemu:U169` (fork `93d0be9`) on 2026-12-13; the rest unchanged

## When to Use

Read before planning any pxdgen speed-up: a PCH/cache, a thread model,
free-threaded Python, a different pool shape, or a fork change to the
cursor walk. Every number here was measured on the setup below. The
inferences are kept apart, in the last section.

## Setup

| Item | Value |
|---|---|
| Host | Intel i9-9900K, 8 cores / 16 threads, 64 GB RAM, `powersave` governor, Ubuntu 26.04.1, kernel 7.0.0-48, glibc 2.43 |
| Load | Shared host. The load average was 20-47 on 16 threads during every run (other jobs), so wall times carry several percent of noise. CPU (user+sys) is given next to wall. |
| Python | 3.14.4 (GIL build, `Py_GIL_DISABLED=0`), venv `toolchains/pxdgen-venv`, Cython 3.3.2 |
| libclang | `clang version 23.1.7 (6532c21545b7)` (`clang_getClangVersion`), bindings `llvm-23.1.7/python/clang` (`CDLL`) |
| pxdgen | `fixes` @ `6e55142`, clean. The store node names `2afb78c`; `6e55142` is later. |
| QEMU | `pyqemu` @ `19e0f1a380`; build tree `qemu-u79-build` (D30/U158 layout, `-Dpxdgen=enabled`) |
| Inputs | (a) the U7 harness, 61 fixtures; (b) `scripts/pxdgen-headers.txt`, 24 headers: 23 in `pxd/common` (12 `common` class, 11 `system`, 2 of them `,defines`), 1 in `pxd/target-arm`; plus the 9-header glib tree |
| Tools | `/usr/bin/time -v`, cProfile, tracemalloc. No py-spy. perf cannot be used (`perf_event_paranoid=4`). No free-threaded interpreter on the host. |

## Correction: where the parallelism is

The node assumes the fork's `ProcessPoolExecutor`. The production pipeline
does not use it:

- `scripts/pxdgen-gen.py:229` runs `pxdgen ... -j 1` once per header.
  Each header is a new process, which parses in-process with no pool.
- `meson.build:4945-5033` defines three `custom_target`s, one driver per
  tree. Each has `build_always_stale: true`, so `ninja pxdgen` reruns
  all three every time, without any stamp removal.
- The only parallelism is ninja running the three trees at once.
  `pxd/common` (23 headers, about 37 s) is the critical path.
- The fork's pool runs only in directory mode, or with several headers
  in one process. It is measured below as a possible future shape.
- The main parse uses options `0` (`PARSE_DETAILED_PROCESSING_RECORD`
  with `-f defines`), not `PARSE_SKIP_FUNCTION_BODIES`. Only the D14
  macro probe parses skip function bodies.

## Wall time (two runs each)

The production runs are unmodified. Every output stamp matched the
pre-run stamps byte for byte (`cmp`).

| Configuration | run 1 | run 2 | user+sys |
|---|---|---|---|
| `ninja -j1 pxdgen` | 45.14 s | 46.77 s | 44.9 / 46.4 s |
| `ninja pxdgen` (default -j) | 37.19 s | 38.17 s | 45.7 / 46.1 s |
| driver `pxd/common` alone | 36.78 s | 37.16 s | 36.5 / 37.0 s |
| driver glib-2.0 alone | 5.14 s | 5.46 s | 5.1 / 5.4 s |
| driver `pxd/target-arm` alone | 2.81 s | 2.87 s | 2.8 / 2.8 s |
| U7 `run.py` (full, PASS=570 XFAIL=4) | 219.5 s | 226.9 s | 215.1 / 220.5 s |
| 12 `common`-class headers, one process each (production shape) | 15.00 s | 16.91 s | - |
| same 12, list mode in one process, fork `-j 1` | 16.53 s | 16.49 s | 16.4 / 16.3 s |
| same 12, fork pool `-j 4` | 5.45 s | 5.43 s | 18.2 / 18.0 s |
| same 12, fork pool `-j 16` (default `cpu_count`) | 2.69 s | 3.45 s | 19.6 / 19.6 s |

The list-mode outputs (`-j 1/4/16`) are byte-identical to
`pxd/common` for all 12 files.

U7 split (`subprocess.run` timed by a wrapper, one run): Cython 131
calls 152.3 s (71 %), pxdgen (`drive.py`) 61 calls 50.4 s (23 %),
gcc 71 calls 11.7 s, git 3 calls under 0.1 s.

## Phase breakdown

The instrumented scratch fork and a scratch copy of the driver time
each phase exclusively. Each phase sums to the `/usr/bin/time` wall
time within 11 ms. Instrumentation added 2-5 s on the common tree,
shown as its own row.

| Phase (`pxd/common`, ms / %) | run 1 | run 2 |
|---|---|---|
| top-level filter: `Namespace.__init__` + `specialize()` under `_child_filter` | 24037 / 59.1 | 23272 / 59.9 |
| `find_namespaces` (TU-wide child walk) | 4095 / 10.1 | 3864 / 9.9 |
| instrumentation (`get_includes`, top-level count) | 2859 / 7.0 | 2714 / 7.0 |
| preprocess + parse (libclang, 23 main + 1 probe) | 2750 / 6.8 | 2629 / 6.8 |
| setup: driver start/imports/compdb, 23x interpreter start + imports + argparse + init | 2491 / 6.1 | 2296 / 5.9 |
| generation (`lines`, imports, macros, module path) | 1325 / 3.3 | 1251 / 3.2 |
| `_same_name_struct_typedefs` (TU-wide) | 1118 / 2.8 | 1040 / 2.7 |
| `DeclCollector.collect` (+ specialize) | 1116 / 2.7 | 1025 / 2.6 |
| process exit/reap, diagnostics, residual | 847 / 2.1 | 783 / 2.0 |
| writes (pxd, collect, install + sha256) | 9 / 0.0 | 9 / 0.0 |
| **sum vs wall** | 40644 vs 40.65 s | 38882 vs 38.88 s |

For glib (5.50/5.37 s), the filter is 43 % and setup 17 %. For
target-arm (2.83/3.31 s), the filter is 45-48 %, generation 12-14 %
and collect 12-13 %. In-process U7 pxdgen time totals 50.1 s: walk
74.5 %, `_pxdgen` imports 7.4 %, instrumentation 6.8 %, parse 6.3 %,
generation 3.5 %.

Fork pool at `-j 16` on the 12 headers (two instrumented runs):

| Pool cost | run 1 | run 2 |
|---|---|---|
| executor creation | 0.7 ms | 0.9 ms |
| creation to first worker header start (fork) | 13.6 ms | 14.1 ms |
| submit (pickles the bound method, so the `PxdGen` instance too) | 12.0 ms | 12.2 ms |
| result delivery lag, mean (max) | 0.99 (3.07) ms | 1.12 (1.71) ms |
| shutdown | 17.3 ms | 19.0 ms |
| first header start to last header end | 2833 ms | 2819 ms |

The pool and IPC overhead is about 45 ms of about 2.95 s. Summed worker
walk time rises from 14.4 s (`-j 1`) to 21.9 s (`-j 16`): the
per-core slowdown is SMT plus host load, not IPC.

## CPU profile (cProfile, `pxd/common`, all 23 processes merged)

The profiled run takes 81.8/83.4 s against 37 s unprofiled. The
proportions hold, the absolute times do not. Both runs agree within
2 %. Run 1 is shown.

Top 20 by cumulative time:

```
 ncalls          tottime  cumtime  function
 23                0.000   78.442  _pxdgen.py:593(main)
 2182/69           0.013   78.441  _u135.py:55(w)             [timer wrapper]
 23                0.001   78.155  _pxdgen.py:204(run)
 23                0.000   78.154  _pxdgen.py:260(merge)
 23                0.000   78.154  _pxdgen.py:297(<lambda>)
 23                0.000   78.154  _u135.py:269(hdr2)         [timer wrapper]
 23                0.014   78.153  _u135.py:163(hdr)          [timer wrapper]
 23                0.006   78.097  _pxdgen.py:343(_parse_file_write_direct)
 23                0.467   55.988  cursors.py:1585(Namespace.__init__)
 7222976/6890616   6.585   51.425  cindex.py:1634(inner)      [cursor_null_guard]
 169460            0.632   49.865  cursors.py:1904(_child_filter)
 209593/172202     0.471   43.580  _u135.py:144(specialize)   [timer wrapper]
 209593/172202     0.594   41.677  cursors.py:32(specialize)
 97758             0.632   26.004  cursors.py:1071(Function.__init__)
 9954463           3.422   22.707  cindex.py:1673(Cursor.is_null)
 403809            0.705   22.380  cursors.py:448(CCursor.__init__)
 10036838         18.229   19.445  cindex.py:1659(Cursor.__eq__)
 405400            0.213   16.762  cursors.py:526(location)
 410480            0.309   16.722  utils.py:224(get_cursor_location)
 410480            1.089   16.412  utils.py:202(containing_space)
```

Top 20 by self time:

```
 ncalls          tottime  cumtime  function
 10036838         18.229   19.445  cindex.py:1659(Cursor.__eq__)  [clang_equalCursors]
 7222976/6890616   6.585   51.425  cindex.py:1634(inner)
 866440            4.136    4.789  cindex.py:291(_get_instantiation)
 9954463           3.422   22.707  cindex.py:1673(is_null)
 253750            3.155    7.718  cindex.py:2283(get_children)
 24                2.766    2.768  cindex.py:3503(from_source)    [clang_parseTranslationUnit]
 4254005           2.589    6.117  cindex.py:646(from_id)
 1028963           2.219    5.380  cindex.py:2193(lexical_parent)
 3750692           2.208    7.533  cindex.py:1893(kind)
 1012439           2.000    3.884  cindex.py:274(from_result)
 4254120           1.961    3.529  enum.py:677(__call__)
 13569873          1.730    1.730  {built-in method builtins.isinstance}
 4254120           1.568    1.568  enum.py:1146(__new__)
 1012439           1.373    1.373  cindex.py:271(__del__)
 508869            1.339    3.916  cindex.py:1899(spelling)
 521404            1.276    3.942  cindex.py:3882(name)
 410480            1.089   16.412  utils.py:202(containing_space)
 1012439           0.989    1.347  cindex.py:144(value)
 882100            0.965    1.162  cindex.py:1949(location)
 1476413           0.913    4.500  cindex.py:2288(visitor)
```

Python vs libclang. cProfile does not record a ctypes foreign call on
its own, so each call's C time lands in the Python caller's self time.
The parse is the only large native block: `from_source` (`2.77 s` of
`78.4 s` profiled) and the timed `parse.*` phase (`6.8 %` of wall).
Microbenchmark, two runs, ns per call:

| Call | run 1 | run 2 |
|---|---|---|
| empty loop | 25 | 21 |
| ctypes `labs()` | 569 | 533 |
| `clang_equalCursors` direct | 888 | 928 |
| `Cursor.is_null()` | 1273 | 1311 |
| `Cursor.kind` (null-guarded) | 2291 | 2425 |
| `Cursor.location.file` | 2014 | 2052 |

The walk is therefore bound by Python and ctypes marshalling, not by
libclang work. The LLVM 23 bindings' `cursor_null_guard` makes about
10 M `clang_equalCursors` calls per common run.

## Memory

| Item | Value |
|---|---|
| per-header process peak RSS, `pxd/common` (production) | 74.0-100.9 MB; largest `hw/misc/unimp.h` 100.9 (`,defines`), `hw/core/boards.h` 95.7 |
| `target/arm/cpu.h` process | 86.5 MB |
| glib processes | 54.2-69.6 MB |
| driver `pxdgen-gen.py` itself | 34.7-34.8 MB |
| high-water, `ninja pxdgen` (largest single process, `time -v`) | 99.4-100.3 MB; the trees overlap, so 3 drivers + 3 pxdgen run at once |
| list mode `-j 1`, 12 headers in one process | 84.7-85.2 MB |
| pool `-j 16`: parent / each worker / sum of 12 workers | 37.1 MB / 63.0-71.7 MB / 790.1-790.2 MB |
| RSS timeline (`boards.h`): after imports / before parse / after parse / end | 21.1 / 39.1 / 79.8 / 85.6 MB |
| tracemalloc peak, Python heap (`boards.h`, `unimp.h`) | 16.5 MB, 21.5 MB, against 112-122 MB RSS with tracing |

Memory is native: the loaded libclang and the TU (about 34-41 MB per
parse). The Python heap stays at or under 21.5 MB, so the tracemalloc
top allocations were not chased further.

## Duplicate work

`Index.parse` was wrapped in the scratch fork. Each TU records its
`get_includes()` closure and its top-level cursors, and which of them
lie in the main header. These counts are deterministic: the
instrumented runs agree exactly.

| Input | TUs parsed | include visits | distinct files | repeat visits | top-level cursors walked | in the main header |
|---|---|---|---|---|---|---|
| `pxd/common` | 24 (23 main + 1 D14 probe for `unimp.h`) | 8301 | 428 | 7873 (94.8 %) | 169,460 | 1,495 (0.88 %) |
| `pxd/target-arm` | 1 | 391 | 391 | 0 | 8,689 | 706 (8.13 %) |
| glib-2.0 | 9 | 1275 | 232 | 1043 (81.8 %) | 14,824 | 469 (3.16 %) |
| all three trees | 34 | 9967 | 444 | 95.5 % | - | - |
| U7 (61 fixtures) | 64 (61 + 3 probes) | 9053 | 445 | 8608 (95.1 %) | 189,348 | 2,448 (1.29 %) |

- Per-header parse counts in `pxd/common`: 321 files (the `qemu/osdep.h`
  closure, glib included) are parsed in all 24 TUs. Next come 2 files
  in 18, 2 in 16, 5 in 15, 1 in 14, 1 in 12 and 12 in 11. Of
  `target/arm/cpu.h`'s 391 includes, 321 are in every common TU and
  375 in some common TU. All 232 glib-tree files are also parsed by
  the common TUs.
- `,defines` headers walk the macro record of every include:
  `registerfields.h` has 18,964 top-level cursors and `unimp.h`
  23,225, against about 5,000 for the others. Their filter costs
  1.6-2.1 s each, against about 0.8 s.
- A header that is almost empty costs the full prefix:
  `exec/memattrs.h` (4 own cursors of 4,903) takes 98 ms to parse,
  738 ms in the filter and 115 ms in `find_namespaces`.

Repeat-visit time share, measured two ways:

1. **Walk.** In the what-if, a scratch patch checks the main-header
   file before `_child_filter` (`src/pxdgen/_u135_whatif.py`, scratch
   only). `pxd/common` drops from 36.8/37.2 s to 19.38/20.91 s
   (-45 %..-48 %), and the stamp is byte-identical. The other TU-wide
   walks still remain in that run (instrumented, 22.5 s):
   `find_namespaces` 4.6 s, the leftover filter iteration 3.0 s and
   `_same_name_struct_typedefs` 1.3 s. At 99 % non-main cursors, these
   are almost all repeat visits.
2. **Parse.** A PCH of `qemu/osdep.h` (`clang -x c-header`, 0.16-0.21 s
   to build, 3.1 MB) replaces `-i qemu/osdep.h` with `-include-pch` on
   the 12 `common`-class headers. Parse time drops from 1152 ms to
   270 ms (-76 %), and the outputs are byte-identical. The walk does
   not shrink: the same 69,685 top-level cursors, 14.4 s before and
   15.9 s after. Wall time is 17.90/17.54 s with PCH against
   16.53/16.49 s without, so no gain shows within the noise.

## Concurrency and the GIL

- **ctypes releases the GIL.** The bindings load libclang with
  `cdll.LoadLibrary` (`CDLL`). Twelve threads, each parsing one TU with
  its own `Index`, run in 1.30/1.23 s at 1 thread, 0.42/0.42 s at 4
  and 0.49/0.46 s at 12.
- **libclang with separate TUs.** Six full runs at 1/4/12 threads
  produced the same 12 output files byte for byte. No crash and no
  mismatch. This is evidence for the test, not a proof of thread
  safety.
- **Thread model (GIL build): slower.** Each header is
  `_parse_file_write_direct` in a `ThreadPoolExecutor`:

  | Threads | run 1 wall | run 1 CPU | run 2 wall | run 2 CPU |
  |---|---|---|---|---|
  | 1 | 16.79 s | 16.54 s | 16.56 s | 16.38 s |
  | 4 | 27.49 s | 37.02 s | 28.85 s | 41.19 s |
  | 12 | 35.92 s | 51.07 s | 37.16 s | 55.57 s |

  The walk makes millions of short ctypes calls. Each call drops and
  takes back the GIL, so the threads contend on the GIL and add CPU.
- **Processes:** see the pool table. At `-j 16` the 12 headers take
  2.7-3.45 s against 16.5 s in one process. The pool and IPC overhead
  is about 45 ms.
- **Free-threaded 3.14t: not measured.** No `python3.14t` is on the
  host (`/usr/bin`, uv-managed 3.12/3.13 only). Installing one is a new
  interpreter dependency.

## Ranking (post-D30 layout, `pxd/common` is the critical path)

Measured effect on `pxd/common` (about 37 s) or on its 12-header
subset:

1. **Stop specialising every TU cursor.** Check the file before
   `_child_filter`. Measured: -45..-48 % wall, byte-identical output.
   This is an output-neutral fork change and needs no design decision.
   After it, the TU-wide walks were about 8.9 s of the remaining 22.5 s
   instrumented: `find_namespaces`, the filter iteration and
   `_same_name_struct_typedefs`. The filter iteration is now U169's own
   file test. Restricting the walks to main-file cursors is not
   output-neutral (`find_namespaces` must keep the `recursive or
   valid_headers` predicate for list, directory and `-r` modes;
   `_same_name_struct_typedefs` must stay TU-wide for the bare-tag
   rule). The safe variant, a
   `valid_headers` short-circuit in `find_namespaces` before
   `is_cppclass`, was measured by `qemu:U171`: -0.40/-0.24 s
   (-2.2/-1.4 %, load ~27 on 16 threads), output identical; not landed.

   **Landed (U169, fork `93d0be9`, 2026-12-13).** The file test now
   runs before `_child_filter`, so a cursor outside the main header is
   skipped without being specialised; if `.location` or `.file` raises,
   the filter reports it, while if only `File.name` raises the cursor is
   kept (not reachable with libclang). Measured on the
   integrated tree, interleaved, load average 15-18 on 16 threads: the
   common driver took 30.56/32.95 s before and 13.46/13.85 s after;
   `ninja pxdgen` twice was 19.72/18.98 s with the three production
   stamps byte-identical to the pre-change copies. The reduction is
   larger than the what-if's -45..-48%, on a less loaded host.
   `test_child_filter_scope` pins that no outside cursor reaches the
   filter. The skip's error tolerance is documented in
   `pxdgen-contract.md` §8 (`qemu:U170`, fork `325650a`). `qemu:U171`
   measured the `find_namespaces` `valid_headers` short-circuit:
   -0.40/-0.24 s (-2.2/-1.4 %) on the common driver at load ~27,
   output identical; not landed. `_same_name_struct_typedefs` stays
   TU-wide (the bare-tag rule); the main-file restriction is rejected.
2. **Run the common tree's headers in parallel.** Through the fork pool
   with a header list, or several driver jobs: 12 headers take
   2.7-3.45 s against 15.0-16.9 s, with 790 MB peak worker memory at 12
   workers. This changes `pxdgen-gen.py`/Meson and ninja's job
   accounting (one custom command would use N cores). That needs a
   signed decision.
3. **PCH/cache of the shared prefix.** The parse is 6.8 % of wall, and
   a PCH cuts it by 76 %. No wall gain is measurable, and the walk is
   untouched. It adds a PCH build step and the rule that its flags must
   match the class flags. That needs a signed decision; rank it low.
4. **Free-threaded Python.** It is the only thread route that could
   scale a Python-bound walk. It is not measured, and it needs a new
   interpreter plus validation of ctypes and `clang.cindex` without a
   GIL. That needs a signed decision. D4 in `.agents/decisions.md`
   assigns the free-threading evaluation to `qemu:U76`.
5. **Thread model on the GIL build.** Measured 1.7x-2.2x slower. Do
   not pursue.

Per-process startup (about 85 ms of interpreter and imports, plus about
30 ms of exit, per header) costs about 2.8 s per common run. List mode
in one process (16.5 s) did not beat 12 processes (15.0/16.9 s) within
the noise.

## Commands

```sh
# Production wall (from the build tree; build_always_stale reruns all three)
cd /media/2TB/mouse/qemu/qemu-u79-build
/usr/bin/time -v ninja -j1 pxdgen ; /usr/bin/time -v ninja pxdgen
ninja -t commands pxdgen | tail -3 > /tmp/opencode/u135-ninja-cmds.txt   # one driver per tree
/usr/bin/time -v bash -c "$(sed -n 1p /tmp/opencode/u135-ninja-cmds.txt)"   # 1 common, 2 glib, 3 target-arm
# U7 (scratch outside the harness default)
cd /media/2TB/mouse/qemu/qemu
PYTHONDONTWRITEBYTECODE=1 PXDGEN_SCRATCH=/tmp/opencode/u135-u7-run1 \
  /usr/bin/time -v python3 .agents/tests/pxdgen/run.py
# Instrumented scratch copy (same commit 6e55142)
cp -a /media/2TB/mouse/qemu/pxdgen /tmp/opencode/u135-pxdgen
#   + src/pxdgen/_u135.py (timers, Index.parse wrapper), hook at the end of scripts/_pxdgen.py
#   + U135_HEADERS list hook, + src/pxdgen/_u135_whatif.py (U135_WHATIF_FILTER=1)
#   driver copy /tmp/opencode/u135-gen.py (per-subprocess and per-phase timing)
U135_LOG=<jsonl> [U135_CPROFILE=<dir>] [U135_TRACEMALLOC=<dir>] \
  python3 /tmp/opencode/u135-gen.py --pxdgen /tmp/opencode/u135-bin/pxdgen <ninja argv, scratch --output-dir/--stamp>
# Fork pool on the 12 common-class headers
U135_HEADERS=/tmp/opencode/u135-list-common.txt /tmp/opencode/u135-bin/pxdgen <class argv> -j {1,4,16} -o OUT include/qom/object.h
# Threads / PCH / ctypes microbenchmark
python /tmp/opencode/u135-threads.py {parse,full} {1,4,12} LABEL
clang -x c-header <class argv> include/qemu/osdep.h -o osdep-common.pch   # then --clang-arg=-include-pch instead of -i qemu/osdep.h
```

The scripts and raw logs are in `/tmp/opencode/u135-*`: `runs/summary.txt`,
`out/*/log.jsonl`, `prof/*/` and `analyze.py`/`dup.py`/`poolan.py`/
`pstats.py`. They are scratch and are not kept.

## Not measured / inference

- **Free-threaded 3.14t:** no interpreter on the host.
- **py-spy and perf:** neither is available (`perf_event_paranoid=4`).
  The native/Python split inside the walk is inferred from cProfile
  and the ctypes microbenchmark, not sampled.
- **Null-guard share:** about 10 M `is_null` calls at about 1.3 µs
  suggests about 13 s of the 37 s. This is inference from the
  microbenchmark and the call counts. Removing it would mean patching
  or wrapping the LLVM bindings, a dependency decision.
- **Filter share:** the 99 % non-main share of the remaining TU-wide
  walks assumes a uniform per-cursor cost. Only the `_child_filter`
  reordering was measured.
- **Process-start timestamps:** taken from `/proc` starttime, they were
  unusable for U7 and are not reported. The U7 pxdgen startup is the
  difference between subprocess wall (54.7 s, instrumented) and
  in-process time (50.1 s).
- **Pool timing:** the measurements use the 12 `common`-class headers.
  The 11 `system` headers need two flag sets (two pools, or a per-header
  argv the fork does not take today).
- **Host load:** the load average was 20-47 throughout. Repeat on an
  idle host before quoting sub-second differences.

## References

- `scripts/pxdgen-gen.py:226-244` (`run_pxdgen`, `-j 1`), `meson.build:4945-5033`
- fork `scripts/_pxdgen.py` (`run`, `_parse_file_write_direct`), `src/pxdgen/cursors.py:1585-1645,1904-1922`, `src/pxdgen/utils/utils.py:24-91,381-402`
- `llvm-23.1.7/python/clang/cindex.py:1625-1673` (`cursor_null_guard`, `is_null`)
- `pxdgen-cross-target.md` (U62 cross-target duplicate cost, D30),
  `pxdgen-analysis.md`, `../../tests/pxdgen/README.md`
