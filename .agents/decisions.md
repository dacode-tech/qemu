# Local design decisions — sign-off record

The todo-mcp store holds the authoritative decision dossiers (options,
recommendation, confidence, blocking edges). This file is the human
sign-off record: when a decision is signed, its resolution and work
order are written here.

Open decisions as of 2026-12-06:

| Store id | Decision | Gates | Recommendation (draft) |
|---|---|---|---|
| `qemu:D1` | Multi-instance isolation strategy | binding boundary, shared-library split, subprocess isolation, two-machine test | Start with subprocess isolation for correctness; deliver the hybrid incrementally |


| `qemu:D4` | Python peripheral execution model | peripheral API, MemoryRegion bridge, lifecycle, error/GIL handling | Main-loop callbacks first; measure before an iothread |
| `qemu:D5` | RTC and synchronization semantics | sync design, performance mode, clock-synchronized mode, RTC policy, measurement | Clock-synchronized with configurable quantization; emulated-timeline RTC by default, host-clock mode optional |
| `qemu:D6` | Remote interconnect transport and protocol | link abstraction, local/remote link, external bridge, fault tests | Dedicated link protocol on QEMU transport primitives, with per-simulator adapters |
| `qemu:D7` | Wi-Fi/Bluetooth model and host bridging | Wi-Fi/BT model, virtual device, host bridge, security note | Both, selectable backend, starting with the virtual model |
| `qemu:D8` | High-level Python API shape | high-level object model and wrappers | Hybrid: expose QOM objects with Pythonic helpers on top |
| `qemu:D9` | Reference-tree reuse and licence boundary | external bridge, Wi-Fi/BT reuse | Behavioural reference for Renode/Simics; qemu-esp only after a licence/provenance review |

Sign a decision through the todo-mcp tool (`decision_update` with
`status: signed` and a `resolution`), then record it below with its work
order.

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

Format for a signed decision:

```
## D<n> — <title>
Store: qemu:D<n>
Signed: <date, by whom>
Resolution: <what was chosen>
On sign-off: <the literal work order, including the design-note/spec edit>
```