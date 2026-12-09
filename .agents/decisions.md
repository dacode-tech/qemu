# Local design decisions — sign-off record

The todo-mcp store holds the authoritative decision dossiers (options,
recommendation, confidence, blocking edges). This file is the human
sign-off record: when a decision is signed, its resolution and work
order are written here.

Open decisions: none. All 17 dossiers are signed as of 2026-12-09; the
signed record follows.

---

## Signed decisions

## D2 — Bindings generator ownership
Store: qemu:D2
Signed: 2026-12-05, user
Resolution: Refactor the modified pxdgen fork in place as a separate
external GPL-3.0-or-later tool, kept outside the QEMU tree. Establish
the output contract (U6) and the regression fixture set (U7) before
behaviour changes (U8). Do not vendor pxdgen code into QEMU; generated
.pxd files are build artifacts.
On sign-off: U6 then U7 then U8 in E2, after the zero-step library
build (U51, E3) lands. The fork analysis and LLVM 23 toolchain are in
`.agents/knowledge/patterns/pxdgen-analysis.md`.

## D3 — Machine definition language boundary
Store: qemu:D3
Signed: 2026-12-05, user
Resolution: SVD-first register maps plus a declarative machine schema
with Python overrides and escape hatches. SVD is a preprocessing source
for register maps, default values and POR/reset values; registers not
covered by the device model warn rather than fault. Fallback
statefulness, warning policy, precedence and build-time-vs-runtime
generation are fixed in U21/U22.
On sign-off: U21 defines the schema and override precedence, then U22
implements SVD parsing and register-map generation. The design input is
already recorded in `.agents/knowledge/patterns/renode-model.md`
("User intent for SVD") and in the `qemu:U22` body. U21 remains gated
by U3 (user review) and U5 (synthesis) in the store.

## D10 — pxdgen target, generation policy and refactor shape
Store: qemu:D10
Signed: 2026-12-06, user
Resolution: Target LLVM/clang 23.1.7, the latest upstream stable.
Generated .pxd files are never hand-edited: any required hand-made
struct or defining declaration is traced to the generator gap and fixed
in pxdgen; the two 2025 `hw/boards.pxd` edits become regression fixtures.
Derive the preprocessor/compile flag set from the QEMU Meson build per
target, not from hand-maintained profiles. Refactor pxdgen's declaration
collection to an iterative worklist/explicit stack; keep only bounded
structural renderers recursive unless separately decided.
On sign-off: U53 derives the per-target flags from Meson; U7 builds the
goldens on 23.1.7; U8 runs R1-R7 (behaviour-preserving) then F1-F9. The
21 lane is not taken unless separately requested.
Note (2026-12-07, user): R4 was taken, then F1 before R7 (R4 -> F1 ->
R7); R7 is re-pinned on the post-F1 goldens (qemu:U59). This reorders
the work, not the policy.
Note (2026-12-07, user): U6's output-contract choices are settled in
`.agents/knowledge/patterns/pxdgen-contract.md`: a1 (local opaque
re-declarations; compare targets in qemu:U62), b2 (numeric `-f
defines`, drop and report the rest; U55/U64), f (package prefix
`pyqemu`, per-target subtree, gated build-time generation, accept
per-target), g (recommendations plus intrinsics/system types). External
library bindings and their Meson delivery are qemu:U63. R6 switches
the seen set to a Cursor key (qemu:U61). Normal pxdgen runs stay
silent; the collector debug output is opt-in through `-v/--verbose`,
default off (F8a, qemu:U65), and F8a precedes R6.
Note (2026-12-07, user): the fork-suite C++ template defect B1 is
tracked as F10 (qemu:U67); B2 is a fixture/contract mismatch, fixed by
qemu:U68 with no generator change. The F1-F9 fix list above therefore
extends to F10 for C++ template rendering.
Note (2026-12-07, user): b2 is best-effort. Strip any number of
balanced outer parentheses around a supported numeric literal and
accept an optional leading unary `+`/`-`; identifiers, other unary
operators and general constant expressions are not evaluated. Every
macro that cannot be emitted is reported at warning level, never
silently. Implementation and fixtures are qemu:U74.

## D11 — Layer boundary: raw generated pxd, wrapper-owned lifetime and errors
Store: qemu:D11
Signed: 2026-12-06, user
Resolution: The generated .pxd tree stays raw Cython declarations.
Lifetime tracking (QOM ref/unref, borrowed pointers, GIL) and error
conversion (`Error **`, return conventions, no `error_fatal`/`error_abort`
reachable from Python) live in the hand-written wrapper layer above it.
On sign-off: U12/U13 expose the raw declarations; U16-U19 implement the
wrappers. This is the first approach to validate; D8 (high-level API
shape) remains open.

## D12 — pxdgen flag and class delivery through Meson
Store: qemu:D12
Signed: 2026-12-06, user
Resolution: Use a per-header compile-class manifest: each binding header
is generated with the flags of the translation-unit class that compiles
it. Add a repeatable `--clang-arg` passthrough to pxdgen. Pass the flags
and header set through Meson: first reuse an existing header/define
collection; if none covers the binding headers, add a dedicated collection
to the top-level meson files behind a configure option, so a default build
does not depend on pxdgen or libclang. Check the existing Meson header
sets before adding a new one.
On sign-off: U9 checks the existing Meson header/define collections and
designs the gated integration; U7 builds the per-header class manifest
and the fixture harness; U8 adds `--clang-arg` in R1 and keeps the
refactor stages byte-identical.

## D13 — pxdgen Meson integration mechanism
Store: qemu:D13
Signed: 2026-12-06, user
Resolution: Option A. Add a `pxdgen` feature option, disabled by
default, and a dedicated header/define collection in the top-level
Meson files. When enabled, a `custom_target` reads
`compile_commands.json` at build time, orders on `genh`, maps each
header's class anchor TU to `--clang-arg`, and stays out of the default
graph. The fork remains an external GPL-3.0-or-later tool; a QEMU-side
mapping script invokes its `pxdgen` console script. If the compdb
dependency proves brittle, fall back to option C as a convenience
target while the U7 fixtures remain the byte-identity gate.
On sign-off: U9 implements the option, the collection, the mapping
script and the custom_target; the default build is unchanged and the
external dependency is gated.
Note (2026-12-07, user): keep the `pxdgen_program` configure option
(option A, not a machine-file `[binaries]` entry); keep one tree per
target, reconsidering per-base-arch only if qemu:U62 shows a material
duplication cost; keep `build_always_stale`, with a depfile to be
verified later (qemu:U69).

## D1 — Multi-instance isolation strategy
Store: qemu:D1
Signed: 2026-12-07, user
Resolution: Start with subprocess isolation: one machine per Python
subprocess with an IPC link, so QOM type/root state and module
initialization stay process-local. Then share more target-independent
libraries and state incrementally toward the hybrid; full factoring of
QEMU mutable globals into an explicit per-instance object is a later
upstream-compatible refactor. The consequences for the bindings and the
Machine API are in
`.agents/knowledge/patterns/multi-instance-isolation.md`.
On sign-off: U31 inventory; U32 decision (satisfied by this record);
U33 shared-library split; U34 subprocess isolation and IPC; U35
two-machine isolation test. The staged sharing/factoring follow-up is
qemu:U75.

## D4 — Python peripheral execution model
Store: qemu:D4
Signed: 2026-12-07, user
Resolution: Start with main-loop-only Python callbacks; measure before
introducing an iothread. Free-threaded CPython and Cython nogil are an
orthogonal later evaluation (qemu:U76), not a dependency of the first
peripheral implementation. The wrapper layer owns lifetime and error
conversion; no Python exception crosses a C callback (D11).
On sign-off: U26 peripheral API; U27 MemoryRegion bridge; U28
realize/reset/unrealize; U29 error and GIL boundary; U30 example and
test. The free-threading evaluation is U76.

## D5 — RTC and synchronization semantics
Store: qemu:D5
Signed: 2026-12-07, user
Resolution: Clock-synchronized mode with configurable quantization and
an emulated-timeline RTC by default; performance mode, host-clock RTC
and an explicit skew policy are options.
On sign-off: U45 writes
`.agents/knowledge/patterns/synchronization-design.md` with the modes,
quantization, CPU-frequency-aware pacing and RTC semantics; U46-U49
implement and measure. No code before U45 review.

## D6 — Remote interconnect transport and protocol
Store: qemu:D6
Signed: 2026-12-07, user
Resolution: A dedicated link protocol with serialization and
authentication, built on QEMU's transport primitives, with
per-simulator adapters behind the link abstraction.
On sign-off: U36 defines the link abstraction and wire protocol; U37
local link; U38 remote network link; U39 external emulator/Verilog
bridge; U40 tests and fault injection.

## D7 — Wi-Fi/Bluetooth model and host bridging
Store: qemu:D7
Signed: 2026-12-07, user
Resolution: Provide both a fully virtual Wi-Fi/Bluetooth model and a
host bridge, with a selectable backend; start with the virtual model
for deterministic tests. The security boundary is the host-bridge and
trust-boundary section of
`.agents/knowledge/patterns/qemu-esp-wifi-bt.md`.
On sign-off: U41 decision (satisfied by this record); U42 virtual
device; U43 host bridge; U44 security-boundary note. Host-visible USB
hub (U77) and user-space vSwitch (U78) are separate evaluations; they
are not part of the first D7 implementation.

## D8 — High-level Python API shape
Store: qemu:D8
Signed: 2026-12-07, user
Resolution: Hybrid: expose QOM objects and layer Pythonic helpers on
top, so ownership stays visible. The generated .pxd stays raw and the
wrapper layer owns lifetime and error conversion (D11).
On sign-off: U16 designs the high-level object model; U17 Machine/CPU/
Memory wrappers; U18 Device/Bus wrappers; U19 error and lifetime
wrappers; U20 runnable example and docs.

## D9 — Reference-tree reuse and licence boundary
Store: qemu:D9
Signed: 2026-12-07, user
Resolution: Renode and Simics are behavioural references only.
qemu-esp implementation code is reusable only after a per-file licence
and provenance review, with the record QEMU policy requires. The
qemu-esp models will have their own wrappers and pxdgen bindings in the
separate qemu-esp fork, so those generated bindings do not create a
licence boundary for pyqemu. The ten ESP32 mask-ROM images remain
without a stated source/licence and are not reused.
On sign-off: U4 is closed (2026-12-07); U42/U43 implement the virtual
and host sides; any qemu-esp code reuse needs a per-file record before
it lands. The bindings for the qemu-esp models stay in that fork.

## D14 — Macro emission for the generated .pxd
Store: qemu:D14
Signed: 2026-12-08, user
Resolution: Emit object-like macros as typed declarations without
initializers: `const <canonical C type> NAME`. The C compiler evaluates
the body; the type comes from a `__typeof__(MACRO)` probe parsed by
libclang, with narrow strings declared `const char*`. Function-like and
empty macros stay dropped and reported. Python visibility is deferred;
a generated `.pyx`/`.py` constants layer is a separate decision.
On sign-off: U83 implements the generator change, updates the U7
fixtures/goldens, the contract note and the `scripts/pxdgen-headers.txt`
comment, and records the remaining drop counts by reason across the
15-header binding set. U64 remains the source for the REG32/FIELD
instantiations.

## D15 — Cross-header declarations in directory mode
Store: qemu:D15
Signed: 2026-12-08, user
Resolution: Option 8, the collector-scope reading of a1. In a
multi-header/directory (`-r`/`-w`) run the collector's scope is the
main header only: every non-main header is external, exactly as in file
mode. `Namespace.valid_headers` keeps its meaning for
`find_namespaces` and `import_strings`; only `DeclCollector` gets the
restricted scope, passed explicitly and not silently reusing the name.
Under a1 nothing but the main header is cimported, so this is the
a1-consistent meaning of directory mode: it changes which files are
generated, not the output semantics. U54's forward typedef closure then
covers a typedef defined in a sibling parsed header, and F3
(`ram_addr_t`/`hwaddr` under `-w`) closes with the same change. The
sibling-only labels (`Skip 2`, `Import 1.5`, `Imported 2/3`) become
unreachable and are retired or rewritten explicitly, with their classify
tests. Options rejected: cimport the sibling pxd (reopens a1's
transitive-cimport failure, the 982 prototype errors and cycles),
Type-API parallel walk (drift, same F3 hole), `extern from` the sibling
header (rendering only), per-header driver loop (subsumed by this).
On sign-off: U85 adds the two-parsed-header U7 fixture (it fails at
32a963b); the undefined-external-record parameter shape (U84 family) is
fixed first or in the same series so no `-w` shape regresses; the
collector scope is passed explicitly; a separate commit retires the
unreachable sibling labels and their tests; q_boards_rw and s03 are
regenerated (q_boards_rw becomes byte-identical to q_boards), the F3
xfails flip, and every other U7/file-mode golden stays byte-identical.
Heavy roster. Reviewer probe: `/tmp/opencode/u85-review/` (one-line
clone of 32a963b; two-header output matches file mode; U7 changes only
q_boards_rw and s03; cxml gains the missing root typedef).

## D16 — glib API floor for the pyx extension
Store: qemu:D16
Signed: 2026-12-09, user
Resolution: Option (a), host-API tree with consumer-side enforcement:
the generated tree keeps the host API for the headers actually used;
every generated C compile includes `qemu/osdep.h` first, and the
hand-written wrapper layer must not call or re-export poisoned or
post-2.66 names. The C compiler enforces the floor at the call site.
The external-library tree is scoped to the headers the Cython files
actually use (qemu-old precedent), not the whole library; the same
applies to other external headers.
On sign-off: U97 implements the consumer-driven library mode and its
header filter (the survey's 80-pxd tree is proof of the recipe, not the
required output); U12 consumes it; the U63 survey note and contract
section 11 record the signed rule.

## D17 — Binding module boundary and shared-library split
Store: qemu:D17
Signed: 2026-12-09, user
Resolution: Option A for the first binding and U12: one target-specific
Cython extension per target, statically linking the U51 `qemu-libs`
whole/no-whole set, with the per-target pxd tree and the glib tree as
Cython include roots and the hand-written wrapper layer owning lifetime
and error conversion (D11). Option C (a shared target-independent core
plus per-target modules) is the E7/U33 target, to be designed after the
U31 global-state inventory. Option B (a shared `libqemu-<target>.so`)
is not the first step. The module name is `qemu._qemu_<target>`
(chosen 2026-12-09): a `qemu` package whose per-target extension is
`_qemu_<target>`; the build-tree import path must not shadow QEMU's
`python/qemu` package. The low-level surface is settled in the U11
note.
On sign-off: U11 writes `.agents/knowledge/patterns/binding-boundary.md`
with A and the C trajectory; U12 implements A as the minimal raw
module; U33 implements C after U31/U12; the U31 inventory supplies the
shareable-vs-per-target set.

Format for a signed decision:

```
## D<n> — <title>
Store: qemu:D<n>
Signed: <date, by whom>
Resolution: <what was chosen>
On sign-off: <the literal work order, including the design-note/spec edit>
```