# Local design decisions — sign-off record

The todo-mcp store holds the authoritative decision dossiers (options,
recommendation, confidence, blocking edges). This file is the human
sign-off record: when a decision is signed, its resolution and work
order are written here.

Open decisions: none. 94 dossiers are signed and 1 is superseded: all 41
earlier dossiers as of 2026-12-20, D44 on 2026-12-21, D46, D47,
D48-D50 on 2026-12-22, D51-D58 on 2026-12-23, D59-D64 on 2026-12-23,
D65-D76 on 2026-12-24, D77 on 2026-12-28, D78-D84, D86 and D87 on
2026-12-29, D88, D89 and D90 on 2026-12-30, D91-D94 on 2026-12-31, and
D95 on 2027-01-01; D85 is superseded by D86 (its qemu-img-based options
were rejected in favour of the in-house qcow API); the signed record
follows.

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
Note (2026-12-19, user): the U21 schema and the OC1-OC11 resolutions
are recorded in
`.agents/knowledge/patterns/machine-definition-schema.md` section 5:
stateful fallback registers with generated VMState migration
(OC1-A/OC7-A), LOG_GUEST_ERROR/LOG_UNIMP with a format-string-keyed
rate-limited warning sink (OC2), model-wins precedence (OC3-A),
construction-time SVD/DTS preprocessing with hash-keyed resolve/cache
(OC4-B, sections 3.3-3.4), the strict common CMSIS-SVD 1.3 subset
(OC5), per-register/field Python hooks allowed (OC6-B, see the D18
note), and the recommended OC8-OC11 choices.
Note (2026-12-28, user; `qemu:U381` item 1): an empty
`<alternateRegister/>` names nothing and is treated as an
`alternateGroup`-only alternate view: it stays out of the normal form
with warning `SVD-ALTERNATE-REGISTER` when it overlaps a normal-form
register, and is `SvdSchemaError` when it overlaps no normal-form
register (never `SVD-ALTERNATE-UNRESOLVED`).  Choice A: clarify the
`svd.py` module docstring and error text to state this explicitly; no
behaviour change, matching `pyqemu/svd.py`, `test_svd.py` and
`machine-definition-schema.md` 3.1.1.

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
test. The free-threading evaluation is U76. The U26 note's section 9
detail resolutions and heavy validation (user, 2026-12-17) are in
`.agents/knowledge/patterns/python-peripheral-api.md` section 10;
U27-U30 implement that section.

## D5 — RTC and synchronization semantics
Store: qemu:D5
Signed: 2026-12-07, user
Resolution: Clock-synchronized mode with configurable quantization and
an emulated-timeline RTC by default; performance mode, host-clock RTC
and an explicit skew policy are options.
On sign-off: U45 writes
`.agents/knowledge/patterns/synchronization-design.md` with the modes,
quantization, CPU-frequency-aware pacing and RTC semantics; U46-U49
implement and measure. No code before U45 review. The Q1–Q10 detail
resolutions (user, 2026-12-17) are in
`.agents/knowledge/patterns/synchronization-design.md` section 11;
U46–U48 implement that section.
Note (2026-12-25, W4 final pass): the STM32MP1 RTC runs on the emulated
timeline: the calendar follows `QEMU_CLOCK_VIRTUAL` through
`PeripheralHandle.vtime_ns` (`qemu:U373`, `3a13c1ea19`), derives
`ck_spre` from `RTC_PRER` at the real `RTCCLK` rate with an exact
phase (`qemu:U391`, `efc6ef50a3`), and raises alarm/wakeup events from
a virtual-clock one-shot timer (`qemu:U386`, `158ce870b8`; the
machine-ready keep-timer rule `qemu:U392`, `44f73a364a`).  The RTC
clock is the RCC's `rtc_ck` qdev clock, not a fixed injection
(`qemu:U393`, `90541e25be`); without an enabled RCC source the calendar
stops.  The RNG is outside the deterministic timeline: its `RNG_DR`
reads the host kernel CSPRNG (`os.urandom`, user decision 2026-12-25;
`qemu:U373`), so values differ between runs and are not reproduced
under icount, lockstep or record/replay; the injectable `source` is a
test hook only.  A deterministic RNG would need a separate record/replay
decision.
Note (2026-12-28, user; `qemu:U390` item 8): the U386 PRER/RTCCLK
fixed-rate question is closed by the 2026-12-25 decision above and the
landed `qemu:U391`/`qemu:U393`: `ck_spre` derives from `RTC_PRER` and
`RTCCLK` is the RCC's `rtc_ck` clock, not fixed 1 Hz/32768 Hz.
DTS/board-derived oscillator rates replacing the `Rcc`
`hse_hz`/`lse_hz`/`lsi_hz` parameters are a follow-up task, not
required for W5.

## D6 — Remote interconnect transport and protocol
Store: qemu:D6
Signed: 2026-12-07, user
Resolution: A dedicated link protocol with serialization and
authentication, built on QEMU's transport primitives, with
per-simulator adapters behind the link abstraction.
On sign-off: U36 defines the link abstraction and wire protocol; U37
local link; U38 remote network link; U39 external emulator/Verilog
bridge; U40 tests and fault injection.
R2 amendment (user, 2026-12-17, after qemu:U213): the peer-neutral
wire contract is normative; QEMU's transport primitives are one
binding, and foreign emulators implementing the contract are
first-class peers. Variant (b)+(d): a transport-agnostic `Link` API in
pyqemu as the reference binding, a versioned language-neutral wire
contract, and adapters (QEMU, direct Python emulator, later
per-simulator). Encoding P1: a protobuf schema is the normative message
schema over the minimal frame (`u32 LE` frame length, `u16 LE` header
length, header, payload) on pluggable transports (loopback, socketpair,
Unix socket, TCP/TLS, pipe/stdio; QEMU chardev is one binding); gRPC is
deferred to qemu:U215. Typed port channels (mmio, mem, gpio, irq, uart,
can, eth) and a CLAIM/GRANT/WAITING time mechanism with the coordinator
as time master; U45/D5 keep the policy. Topology v0 is a coordinator
star with relayed data. QEMU-side endpoint: G3 first per D21; U37
proves the protocol with two Python stub peers first. U101 is decoupled
to async QMP control; the link does not replace QMP lifecycle control.
The concrete contract is in
`.agents/knowledge/patterns/interconnect-protocol.md`.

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
Resolution: Option A was the bootstrap for the first binding and U12
(landed `3e2892b8fb`): one target-specific static Cython extension per
target, linking the U51 `qemu-libs` whole/no-whole set, with the
per-target pxd tree and the glib tree as include roots and the
hand-written wrapper layer owning lifetime and error conversion (D11).
The intended module architecture is option C: a shared target-independent
core plus per-target modules, for code dedup; U33 implements C after
U31/U34. In-process multi-machine stays U75/upstream. Option B (a
shared `libqemu-<target>.so`) is not taken. The module name is
`qemu._qemu_<target>` (chosen 2026-12-09); the U11 note records the
namespace-package import contract and the low-level surface.
On sign-off: U11 is closed with `binding-boundary.md`; U12 implements A
and is landed; U33 implements C after U31/U34; the U31 inventory
supplies the shareable-vs-per-target set.

## D18 — DTS role in the machine model
Store: qemu:D18
Signed: 2026-12-09, user
Resolution: A2. The normalized Python machine IR is the contract; DTS
and SVD are importers into it. The IR/DTS/SVD layers are construction-
time only: they establish the low-level QEMU objects; runtime execution
is C. Runtime Python cost is limited to Python peripherals (E6) and
cross-entity connector communication. This amends D3's
declarative-schema wording.
On sign-off: U21 writes the IR/alias/precedence schema; the 1P track
builds the DTS/SVD importers; U24 proves the IR-built machine equals
the C-built one.
Note (2026-12-19, user): OC6-B is an explicit D18 exception —
per-register/field Python hooks on C/`svd_stub` register blocks are
allowed at runtime, using the same BQL/GIL/no-exception boundary as
`pyqemu/peripheral.py`, with the no-hook C fast path unchanged and a
callback-cost measurement in the implementation. See
`.agents/knowledge/patterns/machine-definition-schema.md` section 5
(OC6).

## D19 — DTS toolchain
Store: qemu:D19
Signed: 2026-12-09, user
Resolution: P1. Preprocess with `cpp` and compile with `dtc -@` to a
DTB, read it with a small Python FDT reader. dtc is provisioned by a
gated build-time dtc under the relevant option (the `pc-bios/dtb`
precedent) or a system dtc; no new unconditional dependency. P2 remains
a diagnostics option; P3/P4 are not the construction path.
On sign-off: U21/U22 implement the DTS importer and the catalog; the
build gains the gated dtc provisioning.

## D20 — Machine construction mechanism
Store: qemu:D20
Signed: 2026-12-09, user
Resolution: M1 first. One generic C machine type in the fork whose
`mc->init` calls one registered construction hook; C callbacks stay in
C and the Python exception boundary is one hook. M2 (Python
`MachineClass` registration) may be revisited later; M3/M4 are not
taken now.
On sign-off: U13/U16 add the hook and the high-level object model; U24
constructs the IR-built machine through it.
Work order note (D25, signed 2026-12-10): the M1 hook is U16; U13
stays low-level-only.

## D21 — External port model and GPIO/analog bridge
Store: qemu:D21
Signed: 2026-12-09, user
Resolution: G3 first. In-process Python peripherals provide the first
external ports. G1 (the GPIO-link device with virtual timestamps) is
deferred until cross-process GPIO/analog is needed; G2 remains a test
mechanism; G4 remains for analog/sensor QOM properties.
On sign-off: U26/U27 implement the Python peripheral and MemoryRegion
bridge; E8 adds the cross-process bridge when needed.

## D22 — DTS/SVD input provenance
Store: qemu:D22
Signed: 2026-12-09, user
Resolution: L-b. Pin the upstream DTS/SVD URLs and keep a local catalog
with hashes. Do not vendor the inputs into QEMU and do not copy them
into the tree; record per-file licence and provenance (D9) before any
exception.
On sign-off: U21/U22 create the catalog and hashes; the importer reads
only the pinned inputs.
Note (2026-12-19, user): the catalogue is TOML (stdlib tomllib) at
`pyqemu/machines/catalogue.toml` in the fork; it carries metadata only
(URL, revision, sha256, size, licence/provenance record), never input
bytes, which live only in hash-keyed project or user-state caches. The
first pinned entry is `stm32f405-svd` from cmsis-svd-data commit
`c65f8551e57c770344d229dcaa0bf838fa29aff4`, sha256
`261c70ebbeb17bc982abc7d3c8e257b78e5a89457ddf2d9655bf2f2502f95134`,
whose per-file licence is `data/STMicro/License.html` (STMicroelectronics
End User License Agreement v1.0: use/copy to develop tools for ST
devices, no redistribution grant). The user approved recording the
metadata only, with no vendoring.
Note (2026-12-28, user, choice A; `qemu:U398` for W5 `qemu:U375`): the
catalogue gains a `firmware` kind for vendor tar archives: the entry
pins the archive (URL, revision, sha256, size, licence record) and a
required `members` list pins each used member by role, archive path,
sha256 and size; `pyqemu.catalogue.InputCache.member` verifies the
archive, streams the one member out of it and installs it, checked
against its pin, in its own hash-keyed cache slot
(`<cache>/inputs/sha256/<member sha256>/<basename>`), and
`InputCache.members` extracts a set in one archive pass; nothing is
extracted into the tree. First entry `stm32mp1-openstlinux`: ST
OpenSTLinux Starter Package 7.0.0 for STM32MP1 (Yocto wrynose, Linux
6.18.37, st-image-weston), URL
`https://www.st.com/cloudfront/publish/STM32MP1_OpenSTLinux_Starter_Package/7.0.0/en/FLASH-stm32mp1-openstlinux-6.18-yocto-wrynose-mpu-v26.11.06.tar.gz`,
archive sha256
`4f70ec442d8e5caf13c56c906fd115ebd127c06862e2535658f3b840d3a09b38`,
1174220502 bytes, with the 18-member STM32MP157C-DK2 OP-TEE SD-card
boot set (TF-A FSBL, fw-config, FIP and manifest, OP-TEE header/pager/
pageable, U-Boot and DTB, uImage/zImage, kernel DTB, metadata,
FlashLayout and the bootfs/vendorfs/rootfs/userfs images). Licence
record: `https://wiki.st.com/stm32mpu/wiki/OpenSTLinux_licenses` (the
top-level ST SLA plus a per-component licence list). The ST site needs
a login, so the user downloaded the archive manually and it is seeded
in the user state cache at
`~/.local/state/qemu/inputs/sha256/4f70ec44.../FLASH-stm32mp1-openstlinux-6.18-yocto-wrynose-mpu-v26.11.06.tar.gz`;
never committed.
Note (2026-12-28, user; `qemu:U399`, `qemu:U400`): firmware provenance
and licence records for W5.  `qemu:U399` (choice A): the IR gains a
`firmware` `SourceKind`; `ResolvedMember.provenance(location)` returns
`Provenance('firmware', entry.id, location, catalog_sha256=member.sha256)`
(the member archive path or role as location, the member pin as
`catalog_sha256`), so a W5 `FirmwareImage`/`BootSpec` cites its pinned
catalogue member and a mismatched pin fails.  `qemu:U400` (choice A): a
pinned vendor firmware archive keeps one archive-level licence/provenance
record on the catalogue entry (top-level SLA plus the `licence_source`
per-component list) and no per-member licence fields; the D22 per-file
rule remains for single-file DTS/SVD inputs and `ArchiveMember` stays
role/path/sha256/size.

## D23 — U33 shared-library shape: C1 (shared TI core plus per-target modules)
Store: qemu:D23
Signed: 2026-12-09, user; amended 2026-12-09
Resolution: C1. One shared target-independent core `.so` plus
per-target extension modules, one target per process; the goal is code
dedup under D17 C. `stub_ss` stays out of the core, per-target state
stays in the extension, and two modules must link the core without
duplicate symbols. Single machine is child-process by default;
in-process single-machine only if the extension owns the signals, the
glib log handler and the main thread. The amendment picks option A for
guarded registration: one target per machine child; a second-target
ImportError is a diagnostic and the process must not use QEMU
afterward; a per-target QOM-init smoke proves one target; no QEMU core
API. A core registration API/rollback remains a U75/upstream option.
On sign-off: U33 implements C1 with the process-model guard and the
symbol check; U34's coordinator starts one target per child. Follow-ups:
U109 (MAINTAINERS), U110 (arm-only core objects), U111 (derived counts).

## D24 — U64 register-constant source: hybrid by layer
Store: qemu:D24
Signed: 2026-12-09, user; amended 2026-12-10 and 2026-12-12
Resolution: Hybrid by layer. The bindings tree (U64/E2) generates the
`A_*`/`R_*`/`_SHIFT`/`_LENGTH`/`_MASK` constants from a synthetic
register-map header that instantiates `REG32`/`FIELD`, plus opt-in real
device headers; E5/U22 uses SVD for machine register metadata; values
are cross-checked for devices both cover. Production scope is synthetic
plus opt-in real headers, not every device. The amendment picks option A
for the rendering: typed `const` declarations (D14 style) with the
correct width, not anonymous `cdef enum` wrappers; a def-return stub and
the 64-bit mask are part of the proof; the fork change gets a new pin.
On sign-off: U64 lands the typed-const fork change, the s22 fixture and
the contract text; E5/U22 records the SVD cross-check (U105). Follow-ups:
U106 (real headers), U107 (F8b), U108 (named anon enum).
2026-12-12 amendment (user, U108 route (a)): a referenced anonymous
enum — a variable or struct field names it and no typedef does — is
rendered like an unreferenced one. Its enumerators become typed const
declarations, the naming variable/field is declared with the enum's
underlying C integer type (layout/ABI-compatible), and no synthesised
`pxdgen_anon_` block is emitted. Named enums and typedef-named
anonymous enums keep the block. A def-return of a referenced enumerator
is part of the proof. An enumerator type that cannot be typed is a
clear generator error or a commented declaration, never an unusable
synthesised enum. The fork change gets a new pin.

## D25 — D20 work order: M1 hook ownership
Store: qemu:D25
Signed: 2026-12-10, user
Resolution: U16. The D20/M1 generic machine type and its registered
construction hook are implemented with the high-level object model in
U16 (the adoption plan's stage 3), not in the U13 low-level surface.
U13 stays hook-free: its object/qdev wrappers are usable without the
BQL until the hook supplies one, and the L3 wrappers stay guard-checked
until then.
On sign-off: U16 adds the generic machine type, the registered hook and
the BQL/phase context; U112 exercises every L3 wrapper under that hook.
D20's "U13/U16" work-order wording is read as U16.

## D26 — U17 CPU realize-failure policy
Store: qemu:D26
Signed: 2026-12-10, user
Resolution: A. A component instantiation failure inside the hook is a
hard, non-recoverable construction failure: `ConstructionError` wraps
the `QEMUError`, the machine is poisoned, `qemu_cleanup()` runs and the
machine never runs. For a CPU, `qdev_realize()` has already put it on
QEMU's global CPU list; unparent it so machine-ready does not find an
unrealized device, but do not unref it. The partial CPU is a deliberate
machine-lifetime leak in the poisoned process. This extends Q4=F2 and
applies to U18 device realize failures too. A spawned machine reports
the failure and the child exits; the coordinator stays usable.
On sign-off: U17 implements it (`add_cpu`, `_Construction._poison`,
`_object_leak`), records the rule in `high-level-api.md` §9 and adds the
caught-failure regression test.

## D27 — U17 machine-property write policy
Store: qemu:D27
Signed: 2026-12-10, user
Resolution: A. `m.props` writes and the `props=` option accept only an
explicit allowlist of safe machine QOM property names, with the
existing value type checks; any other name raises a typed Python error.
Read access is unchanged. The initial allowlist is `dump-guest-core`,
`mem-merge`, `phandle-start` and `suppress-vmdesc`; widening it needs
the same per-property proof that the setter cannot load a file or exit
the process. `dumpdtb` and the file-loading string properties are
excluded.
On sign-off: U17 implements `WRITABLE_PROPS`/`_check_writable`, records
the list in `high-level-api.md` §9 and tests that `dumpdtb` raises
without exiting.

## D28 — U117 ROM-overlap exit: propagate the failure
Store: qemu:D28
Signed: 2026-12-11, user; amended by D29
Resolution: Option 1. Propagate the ROM-overlap failure through
`qmp_x_exit_preconfig()`: `qdev_machine_creation_done()` takes
`Error **` and returns `bool`, sets a summary error instead of
`exit(1)`, and `qemu_machine_creation_done()` propagates it. The pyqemu
driver's post-call Error check raises `QEMUError`; stock QEMU keeps the
fatal exit via `error_fatal`. D29 splits the caller so the stock QMP
path stays fatal.
On sign-off: U117 implements the Error propagation and the
overlapping-loader test, heavy roster.

## D29 — Stock x-exit-preconfig stays fatal on a post-ready failure
Store: qemu:D29
Signed: 2026-12-11, user
Resolution: Option 1. Split the entry point: add
`bool qemu_exit_preconfig(Error **errp)` in `system/vl.c` (declared in
`include/system/system.h`) holding the old body. `qmp_x_exit_preconfig()`
keeps the phase check and stays fatal on a failure after machine
creation started (report + `exit(1)`); a call after initialization
returns a plain QMP error. The pyqemu driver calls the returning helper
and raises. The cgs `!ready` error returns false instead of `exit(1)`
so its message survives the wrapper, and the half-built machine refuses
run/reset/cold reset.
On sign-off: U117 adds the split, the driver call, the guard and the
tests; heavy roster and dual review.

## D30 — Per-base-arch pxd tree generation after U62
Store: qemu:D30
Signed: 2026-12-12, user
Resolution: B. Generate the common/system pxd set once and the
system_target files per base arch. Work order: U158 implements shared
`pxd/common` + `pxd/target-<base_arch>` roots (no copied trees), a
`--scope common|target` driver mode, the Meson alias/stamps and the
pyqemu include paths, and proves the overlaid pxd content is
byte-identical to the per-target trees. U135 re-measures the remaining
per-header parse/walk cost after the layout lands; a PCH/cache/thread
model remains a separate signed decision. No fork change; heavy review.

## D31 — U161 anonymous-record fields: `__typeof__` cname
Store: qemu:D31
Signed: 2026-12-13, user
Resolution: A, with B as the per-field fallback. A named field whose
type is an anonymous struct or union is declared with a GNU `__typeof__`
cname on the synthetic type, `__typeof__(((Owner *)0)->field)`, so the
pxd names the real C type and the field stays usable. The U155
hoisted-copy marker is retired for the same shape and uses the same
cname through the promoted field path; direct and hoisted fields then
agree. The explicit unsupported marker remains for C++ anonymous
members and for any owner or field that cannot be spelled; no
`pxdgen_anon_` name is ever written into C. Anonymous unions switch
from `cdef union X:` to `ctypedef union X "__typeof__(...)"` because
`cdef union X "..."` emits `union __typeof__(...)` and fails C;
anonymous structs already use `ctypedef struct`. QEMU's supported
compilers are GCC/Clang, where `__typeof__` is a reserved extension
(C23 `typeof`), so the generated pxd is deliberately GCC/Clang-only.
Probe 2026-12-13 with Cython 3.3.2, gcc 15.2 and clang 23.1.7 compiled
pointer, array, pointer-to-pointer, `sizeof`, by-value conversion and
the promoted `Two.s1` shape.
On sign-off: U161 implements the fork rendering and test, folds
U162's pointer/three-level/parent-only shapes into that test, updates
`pxdgen-contract` section 4 from pre-existing to Met, regenerates the
affected U7 goldens (`q_arm_cpu` and any other hit), updates
`manifest.json` pins and the U7 README pin row, and runs the fork
suite, full U7 and `ninja pxdgen`. Heavy roster and heavy review.

## D32 — pxdgen C++ struct/union model: cppclass vs unsupported member marker
Store: qemu:D32
Signed: 2026-12-20, user
Resolution: Option A. Make a C++ struct with non-C children a cppclass
(fix the `is_cppclass()` FIXME); amend the contract; nested member
types become Cython-valid at the cost of a broad C++ output change.
On sign-off: U176 (B3) implements the cppclass model in the pxdgen
fork, updates `.agents/knowledge/patterns/pxdgen-contract.md`
sections 3 and 4 and the B1/B3 fixtures/goldens, and reruns the fork
suite, U7 and `ninja pxdgen`. Heavy roster and heavy review.

## D33 — Protobuf runtime/codegen for the D6 P1 link protocol
Store: qemu:D33
Signed: 2026-12-17, user
Resolution: Option 1. Approve the Python `protobuf` runtime plus
`protoc` codegen for the pyqemu coordinator and tooling. The normative
`.proto` file comes from the D6 R2 wire contract
(`.agents/knowledge/patterns/interconnect-protocol.md`); generated
modules are build outputs and are never hand-edited. The dependency is
scoped to the pyqemu Python environment, not the QEMU C build.
On sign-off: U37 records the dependency and its setup, and the note's
open protobuf-runtime choice is closed by this decision.
Note (2026-12-23, user): D52 amends the Python-only scope to permit a
build-time generated C codec from `link.proto` when
`CONFIG_PYQEMU_LINK` is enabled; no protobuf runtime is added to the C
build.

## D37 — U46 performance mode public spelling and observables
Store: qemu:D37
Signed: 2026-12-19, user
Resolution: Option 1. Approve the U46 public spelling and observable
changes A-K as recorded in
`.agents/knowledge/patterns/synchronization-design.md` section 14.1
(`pyqemu.sync.icount_pacing` and its pacing values, the
`performance:` error and WARNING prefix, the performance-mode
`time_status()` per-peer keys, the virtual-time frame stamps of a
non-lockstep spawned child, the advisory CLOCK heartbeat, skew between
peers, the WARNING rate limits, the composition pace, the spawn
refusals and the pacing/RTC reporting scope), and take the three
recommended section 14.4 choices: the composition pace is the slowest
attached peer's; the heartbeat CLOCK is on by default for every
`PeerLink` without a vclock (no opt-in keyword); a frame stamp of 0
means an unclocked sender.
On sign-off: U46 implements nothing further; this decision is the gate
for the U46 commit. U49 consumes the performance-mode `time_status()`
keys as its data source.

## D38 — U23 v0 override target scope: devices/registers/fields only vs broader wiring/memory targets
Store: qemu:D38
Signed: 2026-12-20, user
Resolution: Option B. Extend the U23 v0 override target grammar now to
machine memory, clocks, buses and irq_links, controllers, and device
clock_out/bus/bus_address, in addition to the OC8 merge allowlist.
On sign-off: new store task U278 extends the schema/IR validation and
lowerings for these targets (including unknown-reference and schema
errors) and updates
`.agents/knowledge/patterns/machine-definition-schema.md` sections 2.5
and 5; U24 consumes it.

## D39 — U23 reset semantics: reset_mask metadata vs applied on reset
Store: qemu:D39
Signed: 2026-12-20, user
Resolution: Option A. Reset to `reset` masked to register width and
treat `reset_mask` as validation metadata (current Python model;
matches QEMU register_reset).
On sign-off: no implementation change;
`.agents/knowledge/patterns/machine-definition-schema.md` records the
signed rule and removes the open-question wording.

## D40 — U23 representation and hook-model choices: SourceMismatch placement, add-only hooks, non-native block error
Store: qemu:D40
Signed: 2026-12-20, user
Resolution: Option B. Move SourceSelection/SourceMismatch into
`pyqemu.ir`, extend hook/override deletion, and report per-register
diagnostics instead of one whole-block RegisterSchemaError.
On sign-off: new store task U279 moves
SourceSelection/SourceMismatch to pyqemu.ir, extends deletion and
per-register diagnostics with tests, and updates
`.agents/knowledge/patterns/machine-definition-schema.md` sections 2.5
and 5; U24 consumes it.

## D41 — U266 hooked register-block migration: Python hook state does not migrate
Store: qemu:D41
Signed: 2026-12-20, user
Resolution: Option C. Add a hook-state model: let a Python hook declare
serializable state that the register block migrates with its registers,
through a new VMState extension or a capture/restore callback.
On sign-off: new store task U280 designs and implements the
hook-state serialization model, adds savevm/loadvm coverage for a
hooked register block, and updates
`.agents/knowledge/patterns/machine-definition-schema.md` sections
2.5, 5 and 7; heavy roster and dual review.

## D42 — U282/U284 review points: REG-UNMODELLED warning-only, error-class rule, clock_out meaning, IRQ link ids, `#` reservation
Store: qemu:D42
Signed: 2026-12-20, user
Resolution: Option A for all five points (`qemu:U282`, `qemu:U284`).
(`qemu:U282`)
`REG-UNMODELLED` stays warning-only per D3 (warn-not-fault); `build(m)`
must surface `RegBlockDescriptor.diagnostics` (return or attach,
`qemu:U283`) and must not fail on them. (U284(1)) Keep the `qemu:U278`
error-class split: override target/op/allowlist mistakes and
anonymous-link/empty-id misuse are `OverrideError`; a value that
produces invalid machine IR is `SchemaError`, even when it came from an
override. (U284(2)) `DeviceNode.clock_out` maps the device's local
output name to its QOM output clock name (the name passed to
`Device.clock_out()`/`qdev_get_clock_out`); lowering resolves and
validates it at construction with `dev.clock_out(value)`, and
`ClockRef.output` names the local output resolved through this map,
defaulting to the same string when no map entry exists. (U284(3))
Importers assign deterministic stable ids to generated IRQ links
(derived from the DTS source node path/label and line, unique, no
ordering dependence); `IRQLink(id=None)` is transient raw-importer
output only, the normalized definition rejects an anonymous link as
`SchemaError`, and an anonymous link is not override-addressable
(`add`/`replace` with no id stays `OverrideError`). (U284(4)) `#` is
reserved and rejected in every element id, including device, register
and field ids, so every element is addressable; importers sanitize any
`#` at import and record provenance.
On sign-off: `qemu:U24` records the settled rules and implements
validation/construction (`qemu:U283` surfaces
`RegBlockDescriptor.diagnostics`; U284(2) resolves/validates
`clock_out`; U284(3) assigns importer IRQ-link ids; U284(4) validates
`#` in device/register/field ids). The documentation update in
`.agents/knowledge/patterns/machine-definition-schema.md` sections
2.2, 2.3, 2.5, 2.7, 4.4, 7 and the findings list is done in this
change. U24 also implements the remaining deferred alias rules
(self-alias, `alias_of` cycles, an alias containing its own container).

## D43 — U24 construct-hook protocol and bus_address lowering
Store: qemu:D43
Signed: 2026-12-20, user
Resolution: Single `construct(ctx)` hook for the construct phase (no
`before`/`merge`/`replace`/`after`/`observe` modes on a construct-phase
hook), returning `None`, a `Mapping` (QOM `props` or Python `init`) or
an unrealized, unparented `Device` for a `qom` node; generic
`bus_address` validation and lowering now (`i2c`/`i2c-bus` -> QOM
`address`, `ssi`/`SSI`/`spi` -> QOM `cs`, uint8, `qom`-only, set
before realize/attach).
On sign-off: U24 (commit `baec23c3db`) implements it; the design note
sections are updated.

## D44 — U217 G3 link port: Peripheral API, interrupt model, port-service execution, test shape
Store: qemu:D44
Signed: 2026-12-21, user (after the heavy-explorer report qemu:U299)
Resolution: (1) Interrupt model: amend U230 option B (superseded). A
`Peripheral` declares IRQ outputs; `pyqemu-peripheral` calls
`sysbus_init_irq`; Python callbacks only set pure-Python line levels,
and the Cython trampoline commits the changed levels with
`qemu_set_irq` under the BQL after each callback returns, so Python
itself never calls QEMU (the no-QEMU-calls rule of the callbacks stays).
`include/hw/core/irq.h` is not in `scripts/pxdgen-headers.txt`, so the
commit is a wrapper-side helper (C in the shared core plus the Cython
wrapper; the D11 raw-pxd/hand-written-wrapper split). Link `irq`/`gpio`
ports stay level events (line, level, sender `vtime_ns`; GPIO_LEVEL and
IRQ differ only by port kind and capability; a coordinator links the
same kind and width source to sink); the D6 wire (`link.proto`) is
unchanged; G1 stays deferred under D21 (its `qdev_intercept_gpio_out`
basis is qtest-only). (2) Link ports are declared on the `Peripheral`
(`LINK_PORTS` descriptors like `REGIONS`, validated in Python before
QEMU), with a bound handle on the instance for setting line levels and
emitting events and initiator operations. (3) The QEMU-side port
service runs on the link reader thread with a BQL hand-off: release the
GIL, take the BQL, run the peripheral region dispatch (or callback)
under BQL plus GIL (BQL then GIL), release. (4) The U217 test uses two
spawned QEMU children connected through one coordinator.
Risks recorded: the link thread must re-check realized/released under
the BQL and stop before `Machine.close`; the link thread is not
RCU-registered (matters for a future mem port); the commit's GIL
release around `qemu_set_irq` needs the in-callback guard to allow
C->Python re-entry; per-edge Python cost; a stuck-high line on reset or
an unattached sink. Follow-ups opened under this decision: Python
peripheral GPIO inputs, link-event vtime application, line-level
resync on DOWN/RESET/attach.
On sign-off: U217 implements it (IRQ outputs and the deferred commit,
`LinkPort`/`LINK_PORTS`, the `PeripheralHandle`, the link thread plus
BQL hand-off, the two-child register/interrupt test) and records the
public spelling in the U217 record of
`.agents/knowledge/patterns/interconnect-protocol.md`; it updates
`.agents/knowledge/patterns/python-peripheral-api.md` (U230/D44),
`virtual-clock-hook.md` 13.3 and corrects the stale notes the decision
lists.
Implementation notes (U217 review round, within the resolution, no
amendment): the commit runs after every callback except realize (the
outputs are not connected yet then); a link event set inside a callback
is stamped with the virtual time the wrapper reads under the BQL after
the callback, so Python reads no QEMU clock; the queue of a child's port
service is bounded (`PORT_QUEUE_MAX`, overflow dropped and counted);
one live binding per `Peripheral` instance.
Note (2026-12-25, D44 amendment for timers and clock ports; user):
D44's no-QEMU-call rule is amended, not broken.  `PeripheralHandle`
gained a one-shot `QEMU_CLOCK_VIRTUAL` timer per peripheral
(`timer_mod_ns`/`timer_cancel`/`timer_deadline_ns`, `timer_expired()`
callback; `qemu:U386`, `158ce870b8`): Python only updates a pending
list, the extension commits it after the next callback like IRQ levels,
and the C timer callback runs under the BQL, takes the GIL, guards
against re-entry and calls Python.  Every reset cancels the timer except
the first reset at or after `PHASE_MACHINE_READY` (`qemu:U392`,
`44f73a364a`, `ops->reset` `keep_timer` and per-instance
`timer_ready_reset`), so a request from `realize()` or `build()` survives
with its pending list and may be cancelled or moved in `reset()`;
retire, unrealize and finalize always cancel.  `PeripheralHandle` also
carries `vtime_ns` (`qemu:U373`, `_peripheral_bind(vclock=)`), qdev
clock ports `CLOCK_INPUTS`/`CLOCK_OUTPUTS` with `set_clock`/`clock_hz`
and the `clock_changed(name, hz)` callback (`qemu:U393`,
`90541e25be`), committed with the GIL released and the BQL held as the
IRQ commit is; clocks are the qdev clock tree, not link ports.  Reset
re-drive of IRQ levels in the extension is closed (`qemu:U388`,
`d45cb95925`): `pp_reset_exit` re-drives every output after the hold
phase, so a level Python `reset()` lowered and a held-high attrs-gate
deny line are re-delivered immediately after reset.

## D45 — U303 python IR irq_out: DeviceNode.irq_out on Python nodes (A1)
Store: qemu:D45
Signed: 2026-12-21, user
Resolution: User approved A1 on 2026-12-21: Python IR nodes may declare
irq_out (kind irq, sysbus index lines 0..IRQ_OUTPUTS-1, local label
names); declare only wired outputs and cross-check line < class
IRQ_OUTPUTS at construction via the existing class-import pattern;
remove UnsupportedHookError refusals at pyqemu/construct.py:849-851 and
1086-1087; lowering reuses dev.irq_out[sn].connect(line); existing
override key irq_out (pyqemu/overrides.py:377-379) reused; no irq_in
until U300; update tests/pyqemu/test_construct.py and
machine-definition-schema.md; D6 wire unchanged.
On sign-off: U303 implements it in `pyqemu/construct.py` (a `python`
node's `irq_out` line is an int below `MAX_IRQ_OUTPUTS`, a named or
`NAME[N]` line and a `gpio`-kind source on it are `SchemaError`; the
declared lines are checked against the class's `IRQ_OUTPUTS` by
`prepare` with `check_classes` and again when `build` lowers the node,
`SchemaError`; the link lowers through `Device.irq_out[n].connect`;
`svd_stub`/`unimp` irq_out and Python `irq_in`/clock ports stay
refused), extends `tests/pyqemu/test_construct.py` (rules, overrides,
and an IR-built machine whose Python peripheral drives the controller
line) with the `IrqCounter` fixture in `tests/pyqemu/construct_build.py`,
and corrects the U230-B statements of
`.agents/knowledge/patterns/machine-definition-schema.md` and the U217
record of `.agents/knowledge/patterns/interconnect-protocol.md`.

## D46 — U301 link-event application time: apply on receipt, pass the application time
Store: qemu:D46
Signed: 2026-12-22, user
Resolution: Option D. Option A semantics: received events are applied
on receipt. A past stamp still applies now and is counted late. A
future-stamped event is applied on receipt and is not counted late; the
notes document this early-application limit. The lateness measurement
moves under the BQL, to application time: `events_late` and
`max_lateness_ns` reflect the virtual clock read under the BQL when the
event is applied, not the reader thread's read before the hand-off
(a lower bound in lockstep). Plus option D: the receiver's application
time is passed to `link_event(port, line, level, vtime_ns, ...)` so a
peripheral can see how early or late the event was (an approved public
API change). Tests: real spawned source and sink only (no test-process
`PeerLink` stub source, no hand-built peers, no `_VClock._test_inject`
probe); bounds where host timing races. No D6 wire/`link.proto` change,
no new dependency, no QEMU core change, no new mutable global, U26
callback rules kept.
On sign-off: U301 adds `Peripheral.link_event(port, line, level,
vtime_ns, applied_ns)` (every implementation updated), the extension's
`_peripheral_link_event()` (reads `QEMU_CLOCK_VIRTUAL` under the BQL
before the callback, passes and returns it), `pyqemu.link.Port.event`
handlers may return the application time, which `PeerLink` times the
lateness against; tests in `tests/pyqemu/test_lockstep.py`,
`test_link_port.py`, `test_peripheral.py`; notes: interconnect-protocol.md
section 6 and U301 record, virtual-clock-hook.md 13.3,
synchronization-design.md 14.3/14.5, python-peripheral-api.md.

## U316 — Retire SpawnedMachine.endpoint (option C)
Store: qemu:U316 (task-level sign-off on the finding; no D-numbered
decision dossier was opened for this choice)
Signed: 2026-12-22, user (after the heavy-explorer report)
Resolution: Option C. Retire the public `SpawnedMachine.endpoint`
property: QMP control is `.qmp()`, events stay private until U313
settles their public spelling, and D6 link data comes from the
caller's `Link`/`.peer_id`. The old property and its U312 client
binding remain in git history (`e01fa52e09`, `6b7728aa6c`); a proper
public control object can be reintroduced later if needed (options
D/E belong to U313). No new external dependency; `_QMPClient` stays
private.
On sign-off: U316 removes `SpawnedMachine.endpoint` from
`pyqemu/board.py`, updates `tests/pyqemu/test_highlevel.py` and
`tests/pyqemu/test_subprocess.py`, and corrects
`high-level-api.md`, `interconnect-protocol.md` section 9/index,
`synchronization-design.md` and `virtual-clock-hook.md`.

## U313 — Public QMP event API: listener/async-iterator object (option C)
Store: qemu:U313 (task-level sign-off on the finding; no D-numbered
decision dossier was opened for this choice)
Signed: 2026-12-22, user (after the U316 heavy-explorer report)
Resolution: Option C. The public QMP event API of `MachineProcess` and
`SpawnedMachine` is a listener/async-iterator object: a dedicated object
delivers QMP events to a registered listener and/or yields them through
async iteration. This supersedes keeping the synchronous buffer methods
as the public event spelling (option A) and adding native async methods
on the machine (option B). No public QMP client object is reintroduced
(`SpawnedMachine.endpoint` was retired by U316); the U316 report's
endpoint options D (public control type) and E (async escape hatch)
were not chosen. No new external dependency; `_QMPClient` stays
private; D1 per-machine isolation and the U101/U312 no-unbounded-listener
invariant stay. The U101 synchronous buffer methods currently landed on
`MachineProcess` (`max_events`, `events_dropped`, `drain_events`,
`wait_event`) are subject to qemu:U317, which may keep them as the
synchronous face of the object or retire them with user agreement.
Implementation is tracked in qemu:U317.
On sign-off: U317 implements the listener/async-iterator event object
for `MachineProcess` and `SpawnedMachine`, with tests and updated notes
`high-level-api.md` and `interconnect-protocol.md` section 9. U313
closes on this record.

## D47 — U78 user-space L2 vSwitch: build now in E8 (P2 + P1, V0, D-strict)
Store: qemu:D47
Signed: 2026-12-22, user (after the U78 evaluation note)
Resolution: Option A: build the pyqemu user-space L2 vSwitch now in E8,
over the D6 `eth` link ports (`STREAM_DATA`, one frame per message).
Placement: both P2 (a medium inside the coordinator; the placement that
works in lockstep) and P1 (a switch that is an ordinary link peer, so a
foreign switch gets the same treatment), on a shared P3 forwarding core.
VLAN scope for the first build: V0 (802.1Q tags pass through untouched;
one learning table). Lockstep ordering: D-strict (the medium buffers a
quantum's frames and forwards them at the barrier, ordered by
`(vtime_ns, ingress port id)`). Performance mode forwards on receipt.
MAC aging uses virtual time in clock-synchronized mode and host time in
performance mode. Uplink: Linux is the primary target, using QEMU's own
host networking (tap/bridge); slirp only when the user asks for it;
vmnet on macOS. The uplink is off by default, at most one per segment,
and there is no STP. The first `eth` model/endpoint comes with the
vSwitch tests and implementation; it is not a separate prerequisite
decision. The P1 originator-timestamp forwarding (a `vtime_ns`
parameter on `PeerLink.stream_send`) is a public API change and is
**not approved** by this record; it needs separate approval. No D6 wire
change and no new external dependency.
On sign-off: E8 builds the vSwitch in this order:
- the P3 forwarding core (learning, unknown-unicast/broadcast/multicast
  flooding, bounded table, the dual aging clock, per-port counters);
- the P2 coordinator medium with D-strict ordering in lockstep;
- the P1 switch peer (its timestamp forwarding waits for the API
  approval above);
- the V0 tag pass-through;
- the QEMU-way uplink adapter (off by default, one per segment);
- the first `eth` model/endpoint, together with the tests.
Tests run over `eth` ports with stub peers (as `test_can_eth`) and then
with the endpoint. Notes: update
`.agents/knowledge/patterns/pyqemu-vswitch.md` (the evaluation and
decision record), and `interconnect-protocol.md` and
`pyqemu-adoption-plan.md` where the medium or the endpoint changes them.
No new external dependency.
Clarification (2026-12-22, user, at the U326 review), user-confirmed:
the D-strict key `(vtime_ns, ingress port id)` means the stamp on the
master timeline (`vtime_ns` minus the sending participant's base); a
sender that is not a lockstep participant gets the master time of the
last barrier; the tie-break is the segment attach index, not the wire
port id. A copy the P2 medium forwards to a participant carries that
participant's base plus the stamp (rebased onto the receiver's
timeline), so the one-quantum lateness bound holds with unequal bases.
No wire change.
Implementer choices in U326, not part of the user's clarification (the
user may revisit them; `pyqemu-vswitch.md` section 10): a copy for a
receiver that is not a participant carries the master-timeline stamp;
a participant's stamp is clamped to the granted quantum; each port may
hold only its fair share of the D-strict buffer.
Follow-up (2026-12-22, user): D47 open items 1, 5 and 6 are resolved
by D48, D50 and D49 respectively.
Follow-up (2026-12-31, user): D47 open item 4 (the host-uplink adapter
shape) and the U328 vSwitch public names are resolved by D93.

## D48 — PeerLink.stream_send optional vtime_ns for P1 timestamp forwarding
Store: qemu:D48
Signed: 2026-12-22, user
Resolution: Approve an optional `vtime_ns` parameter on
`PeerLink.stream_send` (default `None` = the sender's own clock), so
the P1 switch peer can forward the originator's timestamp. Resolves
D47 open item 1 (P1 originator-timestamp forwarding). No D6 wire
change and no new external dependency.
On sign-off: U327 adds the optional `vtime_ns` parameter to
`PeerLink.stream_send`, with tests, and updates the notes
(`pyqemu-vswitch.md` section 2.2 and section 9).

## D49 — First eth endpoint: E3 fork C netdev backend with vtime_ns
Store: qemu:D49
Signed: 2026-12-22, user
Resolution: The first `eth` endpoint (`qemu:U329`) is **E3**: a fork C
`netdev` backend speaking the D6 wire contract with `vtime_ns` (new C;
G1-style binding). Resolves D47 open item 6 (the E1/E2/E3 choice,
`pyqemu-vswitch.md` section 6). No new external dependency; no D6
wire change.
On sign-off: U329 builds the E3 C netdev with `vtime_ns`, tests and
`scripts/checkpatch.pl`, respecting QEMU's code conventions and the
security boundary in `docs/system/security.rst`; updates the notes.

## D50 — Export the U326 vSwitch spelling as public API
Store: qemu:D50
Signed: 2026-12-22, user
Resolution: Approve exporting the U326 vSwitch spelling as public API:
`Coordinator.add_segment`/`segment`, `EthSegment`
(`attach`/`status`/`mac_table` and options), and `pyqemu.link.switch`
`ForwardingCore`/`Verdict`/`PORT_COUNTERS`. Resolves D47 open item 5
(the public spelling). Export implementation is task `qemu:U330`; the
spelling is approved but not exported yet. No new dependency and no
D6 wire change.
On sign-off: U330 exports the spelling from `pyqemu.link`, adds tests,
and drops the provisional wording in `pyqemu-vswitch.md` section 10
and `interconnect-protocol.md` "Open choices".

## D51 — E3 QAPI netdev surface: x-pyqemu-link arm
Store: qemu:D51
Signed: 2026-12-23, user
Resolution: Public QAPI Netdev union arm named `x-pyqemu-link`
(unstable feature; `--enable-pyqemu-link` / `CONFIG_PYQEMU_LINK`
default off), with options `id`, `chardev`, `peer-id`, `port` (default
`eth`), `auth=none|tls|token`, `token-secret`, `heartbeat-ms`. Work
order U329; works in stock and pyqemu children. This is the fork's
first QAPI change.
On sign-off: U329 implements the `x-pyqemu-link` QAPI arm and the E3
netdev behind the default-off build gate (D49, D56), with tests and
`scripts/checkpatch.pl`.

## D52 — E3 D6 wire codec: build-time generator
Store: qemu:D52
Signed: 2026-12-23, user
Resolution: Use a build-time generator from `link.proto` (protoc
descriptor set or an in-tree generator) to produce the C codec; no
protobuf runtime dependency in the C build; build-time tooling required
only when `CONFIG_PYQEMU_LINK` is enabled. Amends D33's Python-only
scope to permit build-time generation, not a C runtime.
On sign-off: U329 implements the build-time generated C codec behind
`CONFIG_PYQEMU_LINK`, with the D33 clarification recorded in
`.agents/decisions.md`; no protobuf runtime is added to the C build.

## D53 — E3 vtime_ns source: QEMU_CLOCK_VIRTUAL always
Store: qemu:D53
Signed: 2026-12-23, user
Resolution: E3 stamps `QEMU_CLOCK_VIRTUAL` on TX (under BQL) and
applies frames on RX at `qemu_send_packet`, with advisory CLOCK
heartbeats and lateness counters. No lockstep claim; D47
non-participant rules still apply.
On sign-off: U329 implements the `QEMU_CLOCK_VIRTUAL` TX stamp under
the BQL, RX application at `qemu_send_packet`, advisory CLOCK
heartbeats and lateness counters in E3.

## D54 — E3 transport: chardev id
Store: qemu:D54
Signed: 2026-12-23, user
Resolution: E3 takes a `chardev=` id and reuses existing fd/unix/tcp
chardevs plus `tls-creds`/`tls-authz` authorization; no new
transport/TLS code in the netdev.
On sign-off: U329 wires the E3 netdev to an existing chardev id and
reuses chardev TLS/authorization; no new transport or TLS code.

## D55 — E3 lockstep role: advisory-only
Store: qemu:D55
Signed: 2026-12-23, user
Resolution: E3 is advisory-only: own peer id, no `time.lockstep`
offered; coordinator admits it but never claims it; in
clock-synchronized mode its frames use the master timeline and its
`vtime_ns` does not affect ordering. P2 `EthSegment` remains the
lockstep placement.
On sign-off: U329 implements E3 as an advisory-only peer (own peer
id, no `time.lockstep` offered) and documents that P2 `EthSegment`
remains the lockstep placement; D47 open item 2 (P1 in
clock-synchronized mode) stays open.

## D56 — E3 security gate: default-off fork config
Store: qemu:D56
Signed: 2026-12-23, user
Resolution: E3 is behind a default-off fork build gate
`--enable-pyqemu-link` / `CONFIG_PYQEMU_LINK`; E3 is only compiled
into `qemu-system` when explicitly enabled. Notes must state that a
build with E3 is not TCG-only and frame the security boundary
accordingly; no vulnerability is classified here.
On sign-off: U329 adds the default-off Meson option/define and the
conditional build, and updates the notes to state that a build with E3
is not TCG-only and to frame the security boundary accordingly.

## D57 — P1 partner link-state notice: per-port RESET via coordinator
Store: qemu:D57
Signed: 2026-12-23, user
Resolution: A1: when a link partner's session goes DOWN, reconnects (new
session binds), or sends a RESET notice, the coordinator sends
`MSG_RESET` to the linked peer's bound port (`Envelope.port` = recipient
bound id, reason text) without holding `coord._lock` across the send;
`PeerLink` handles inbound `MSG_RESET` by invoking an optional per-port
reset callback (a new optional `Port` field or equivalent), and
`SwitchPeer` flushes that port's MAC entries. `link.proto` is unchanged;
D6 protocol docs allow the coordinator-to-peer RESET lifecycle notice
while peer-to-coordinator RESET/session-level handling stays unchanged.
P1 remains advisory-only (D47 open item 2 open); P2 `EthSegment`
unchanged.
On sign-off: U334 implements it with tests and updates the notes.

## D58 — P1 SwitchPeer public spelling and export
Store: qemu:D58
Signed: 2026-12-23, user
Resolution: keep the name `SwitchPeer` and export it from `pyqemu.link`
with `__all__`, docstring and export tests; `pyqemu.link.switch` keeps
`SwitchPeer`/`ForwardingCore`/`Verdict`/`PORT_COUNTERS` public. Resolves
U333; D50's export list is extended by `SwitchPeer`. Work order U333.
On sign-off: U333 implements it with tests and updates the notes.

## D59 — STM32MP1 topology: 2xCortex-A7 cluster in one pyqemu instance, Cortex-M4 in a second
Store: qemu:D59
Signed: 2026-12-23, user
Resolution: Option A. The 2xCortex-A7 cluster runs in one pyqemu instance
(one pyqemu-board) and the Cortex-M4 in a separate pyqemu instance; the
link carries the control path (mmio/irq/gpio). Native A7 SMP semantics
(shared GICv2, arch timers, LDREX/STREX, barriers, coherency) stay inside
one QEMU process; Option B (three single-CPU instances) is rejected
because SMP semantics do not survive a link round trip; Option C (one
heterogeneous pyqemu instance with all three CPUs) is not taken now.
On sign-off: multi-CPU pyqemu-board support (currently max_cpus=1) is
required.
Note (2026-12-28, user; `qemu:U407`, gdb endpoints): `qemu:U407`
(choice B): guard the multi-CPU GIC current-CPU lookup against
`current_cpu == NULL` in `hw/intc/arm_gic.c` (fall back to CPU 0 as the
qtest/single-CPU path) and emit a warning when the path is reached; add
a test proving a main-thread GICD read on a 2-CPU GIC is guarded and
does not trip UBSan, keeping the guest-side read test.  Also plan gdb
debug endpoints for multi-core and multi-instance debugging
(Renode-like): one gdb target per pyqemu instance — the 2xCortex-A7
cluster as one target with two threads (QEMU's gdbstub maps a
`CPUCluster` to a GDB process) and the Cortex-M4 in its second instance
as a separate gdb endpoint.  `pyqemu/board.py` currently emits no
`-gdb`/`-S`; planning task `qemu:U410`.

## D60 — Cross-instance memory model: M1 shared memfd RAM plus M2 link MMIO windows
Store: qemu:D60
Signed: 2026-12-23, user
Resolution: M1+M2. Shared data (MCU SRAM / shared SRAM / DDR windows
visible to both instances) uses M1: shared memfd (Linux; shared file
later) mapped into both QEMU children, with access control at region
granularity by mapping only the permitted windows per instance. Small
control windows use M2: link-served mmio ports from Python peripherals
(existing G3/U217). M2-only is rejected for bandwidth and DMA; M1-only is
rejected for small control windows where link access is simpler.
On sign-off: the design notes record the caveats: no executable shared
memory across processes, per-process icount/dirty state, guest coherence
via barriers/atomics, memfd Linux-only (Windows later via shared file).

## D61 — STM32MP1 first target: full secure boot flow and NS/S memory views in our implementation
Store: qemu:D61
Signed: 2026-12-23, user
Resolution: Option A. STM32MP1 is the first board target and uses the full
boot chain (TF-A/TEE, U-Boot, OS) with secure context switches; NS/S
memory views and execution are handled in our implementation on top of
QEMU's Cortex-A7 TrustZone primitives. Direct kernel/initrd/dtb boot
remains an optional machine-definition mode. Option C is not the
milestone; GD32 comes later (no tech docs on hand).
On sign-off: the full boot chain and secure context switches; the design
wave also surveys architecture-specific machine-builder features beyond
arm32/arm64.
Note (2026-12-24, user review): W5 brings the boot chain up step by
step — FSBL/TF-A, then OP-TEE (BL32), U-Boot, Linux. A direct-boot
Linux smoke run is not the first boot milestone: TF-A/OP-TEE run-time
services are absent in that mode and newer kernels hang. The D69
direct-boot mode remains an optional machine-definition mode, not the
W5 gate.
Note (2026-12-25, user): the static secure map of G11 is narrowed to
the only memory that is secure-only for good — the boot ROM. SYSRAM,
BKPSRAM, TAMP, BSEC and the peripherals the ETZPC makes secure at
reset are enforced by the gate/TZMA devices (`qemu:U380`), not by a
permanent view mapping, and must be openable by firmware; the machine
docstring does not claim a derivation from ETZPC reset defaults. The
W4 machine definition (`pyqemu/machines/stm32mp157c_dk2.py`, U368) is
in place with the secure/non-secure views; the boot handoff itself
remains W5.
Note (2026-12-25, W4 final pass): the narrowed G11 map is implemented in
the machine and IR (`qemu:U380`, `7a59d81080`): ROM permanently
secure-view-only, SYSRAM behind the ETZPC TZMA1 port, the 13 reset-secure
DECPROT indices behind `pyqemu-attrs-gate` driven by the ETZPC (all 81
assigned indices since `qemu:U383`, `bbfbd607b0`; see the D65 note),
TAMP/BSEC left to their own register security, and the real TZC-400 in
front of DDR (DECERR until firmware opens it).  The W4 handoff helper
(`qemu:U374`, `7576ad5aef`) parses the STM32 v1 image and writes the
160-byte BootAPIContext at `0x2FFC0000`; the D68 view loader, the pinned
prebuilt images and the boot chain remain W5.  W5 risks: `auth_status`
`0x7CFDD351` vs TF-A `AUTH_NO=0`, signed-image checksum tolerance, D68
loader, RCC reset-domain/LSI confirmations, `handoff_boot` does not
program `RCC_BDCR` (a boot without TF-A must program the RCC), and the
TZMA1 `R0SIZE` pages-1 TF-A sp_min mismatch.
Note (2026-12-30, D90, `qemu:U472`): ETZPC DECPROT index 6 is reserved
(RM0436 Table 94), so the map gates 80 assigned indices (74 gates and 6
RAM ports), 12 reset-secure; the `gpioz-gate` taken from the OP-TEE
header id 6 is removed and GPIOZ, TrustZone-aware by its own
`GPIOZ_SECCFGR` (RM0436 Table 87, 13.3.16, 13.4.12), is the C
`stm32mp1-gpio` with `secure-pins` 0xFF (non-secure accesses to a secure
pin's bits RAZ/WI, no bus error).

## D62 — STM32MP1 peripheral source: re-implement from user-authored private Renode models
Store: qemu:D62
Signed: 2026-12-23, user
Resolution: Option A. The user authored the STM32MP1 Renode models and
they were never public, so no third-party licence constraint applies.
Record provenance as user-authored private models; re-implement in this
tree under QEMU conventions. Hot/high-rate peripherals should be C qdev or
the C register block; control/low-rate peripherals may be Python
peripherals.
On sign-off: any reuse of public third-party code still needs a licence
check and a user decision.
Note (2026-12-24, user review): provenance wording approved —
behaviour comes from the user's private models (D62); TF-A struct
layouts are recorded as BSD-3 facts; upstream Renode MIT models are
behaviour references only, no code is copied; no private project names
or paths appear in tracked files.
Note (2026-12-25, user): the G14 provenance wording above is kept
unchanged. W4 status: the C devices (TZC-400, ETZPC, SDMMC2) and the
eMMC partition backing landed in `hw/`; RCC is a Python peripheral
(user decision); the DK2 machine definition landed under
`pyqemu/machines/`. The Python ports (BSEC, HSEM, RNG, RTC, IPCC,
TAMP; `qemu:U373`), I2C v2 with the STPMIC1 slave (`qemu:U372`), the
A32 ROM stub (`qemu:U374`) and the gate/TZMA machine wiring
(`qemu:U380`) were open at this pass and landed later the same day
(final note below).
Note (2026-12-25, W4 final pass): the G14 provenance wording is
unchanged.  W4 complete status: TZC-400, ETZPC (TZMA ports), SDMMC2,
I2C v2, STPMIC1 and the eMMC partition backing are C devices in `hw/`
(`21fa7f1ebd`, `d1ce0b51f4`, `f15cf84a18`, `5d0db15dd0`,
`7a59d81080`); RCC and BSEC/HSEM/IPCC/RNG/RTC/TAMP are Python
peripherals in `pyqemu/machines/` (`3a13c1ea19`); the rewritten A32 ROM
stub source is in the tree with a `build_by_default=false` blob rule
(`7576ad5aef`).  No private names or paths are recorded.  Open
follow-ups are store nodes `qemu:U381` (U368 low nits), `U384` (U380
low; item 4 fixed by `U383`), `U385` (U374 low), `U390` (timer facility
low and U391 low doc nits), `U394` (RCC->RTC low: VSWRST write
dropping other bits, clock range above ~2 GHz doc, tuple/list check,
WUTWF gated, rtc_hz constants, `_realize` vtime, RCC_RDLSICR/RTCDIVR
reset and LSI confirmation, VSWRST backup regs, DBP/TZCR/LSECSSD, W5
handoff RCC program, MAINTAINERS) and `U395` (RAM DECPROT targets
SRAM1..4/RETRAM now behind MMIO-only attrs gates: TCG code-fetch slow
path, ROM loader silently skips writes, DMA bounce; user decision needed
between attrs gate and TZMA-style IOMMU port, related D59/D60).  Closed
on 2026-12-28: `U378` (`317e13f4c8`, SDMMC2 post-load hardening and
tests), `U379` (`3109fb9740`, eMMC backing docs/bounds/tests),
`U382` (`b7e626c551`, I2C general call and unrealize MMIO guard),
`U388` (`d45cb95925`, exit-phase IRQ re-drive; HSEM protobuf skip
documented) and `U396` (`690016b215`, strict pinned-SVD gates; TT_FDCAN
window 0x3000 includes CCU; FDCAN message RAM deferred).  `qemu:U383`
(all-81 DECPROT gates) is closed with `bbfbd607b0` (see the D65 W55
note).
Note (2026-12-28, user; `qemu:U409`): the STM32MP1/board CAN support is
an FDCAN behaviour peripheral model plus a Linux SocketCAN host bridge
(classical and FD frames, vcan/native/SLCAN), similar in spirit to
Renode's host-integration/can.html; Renode's `STM32_FDCAN.cs`, `MCAN.cs`,
`MCAN_Structures.cs`, `STMCAN.cs` and `SocketCANBridge.cs` are behaviour
references only (MIT, no code copied; G14 wording unchanged); the pyqemu
API differs from Renode; needed for the GD32 machine; design analysis is
`qemu:U418` (heavy explorer) before implementation.

## D63 — DTS importer: partial MachineIR plus prebuilt cached DTB
Store: qemu:D63
Signed: 2026-12-23, user
Resolution: Option A. The importer uses cpp + dtc -@ -> DTB -> small
Python FDT reader -> partial MachineIR (D19), with hashes/caches keyed by
inputs, includes, overlays, flags and tool identity
(`machine-definition-schema.md` section 3.4), catalogue-pinned sources
(D22, no vendoring) and SVD cross-check. The compiled DTB is a
first-class cached output reusable for guest boot and the optional
direct-boot mode. dtc is gated build-time or system-provided (none
currently installed). Hand-written IR stays legal.
On sign-off: new E5 task implementing the importer and cached DTB.

## D64 — Proteus VSM bridge: separate foreign bridge, SimBridge stream/lockstep later, advisory clock first
Store: qemu:D64
Signed: 2026-12-23, user
Resolution: Option A. The bridge runs outside QEMU and talks to pyqemu over
the D6 wire protocol (SimBridge/PeerLink kind=foreign); SimBridge gains
stream ports and a future lockstep mode, but the first mode is advisory
CLOCK with the mode selectable later. First transport is TLS TCP over the
same 1 GbE network (existing transport); a native Windows pyqemu port is
a later alternative, not the first path.
On sign-off: work starts after STM32MP1 bring-up; VSM 2.00 SDK details
await the user receiving Proteus.

## D65 — STM32MP1 view model: generic views and link props plus C gate devices (DX1)
Store: qemu:D65
Signed: 2026-12-24, user
Resolution: Option 3, hybrid. pyqemu-board gains generic machine-owned
address-space views (Machine.add_view, a view accepted wherever
container= is accepted) and link-valued properties (Region/View/Device
set with object_property_set_link) so a CPU can carry memory/secure-memory.
Runtime filtering on STM32MP1 (ETZPC DECPROT, TZC-400) is modelled by
ordinary C gate devices in the platform layer; a Python peripheral cannot
forward an access. Views and link props stay generic (x86 SMM, M-profile,
RISC-V); link props are required in any case (armv7m needs a memory link).
On sign-off: W1 heavy implements views and link props in
pyqemu/qemu/pyqemu-board.c/.h, pyqemu/qemu/_qemu.pyx and
pyqemu/board.py, verified by pyqemu-memory-arm plus a secure-view test;
ETZPC/TZC-400 gate devices follow in W4.
Note (2026-12-24, user review): C device placement is the upstreamable
hw/ tree, not fork-local pyqemu/qemu/. ETZPC/TZC-400 are planned as
near-real-world devices with actual faults and denies: TZC-400 DDR
region filters produce a violation IRQ plus a bus error
(DECERR/SLVERR); ETZPC per-peripheral DECPROT drives the
pyqemu-attrs-gate deny lines, with the U361 reset re-drive (the
controller re-drives deny after reset); register behaviour follows
RM0436 and TF-A.
Note (2026-12-25, user): ETZPC DECPROT `0b01` is expressed with
per-direction deny inputs on `pyqemu-attrs-gate` (`qemu:U376`):
unnamed inputs 0/1 deny a world in both directions, and named
one-line inputs deny-secure-read, deny-secure-write,
deny-nonsecure-read and deny-nonsecure-write deny that world in that
direction only. The ETZPC drives `deny-secure` to unnamed 0 and
`deny-nonsecure-read`/`deny-nonsecure-write` to the same-named inputs,
so `0b01` passes non-secure reads and refuses non-secure writes.
`qemu:U380` wires the gates. W4 landed `hw/misc/tzc400.c` and
`hw/misc/stm32mp1_etzpc.c` (`qemu:U371`), with the U361 reset exit
phase re-driving all three ETZPC deny lists; at the U377 pass the ETZPC
TZMA registers drove nothing yet and the DECPROT index mapping was not
in the device (completed by U380, final note below).
Note (2026-12-25, W4 final pass): `qemu:U380` (`7a59d81080`) wires the
narrowed G11 map in the machine.  `hw/misc/stm32mp1_etzpc.c` and
`include/hw/misc/stm32mp1_etzpc.h` add
TZMA0/TZMA1 IOMMU filter ports (sysbus regions 1/2 with downstream
links and size properties; 4 KiB granule, a write or reset that changes
the secure size unmaps translations); the SYSRAM view sits behind TZMA1
at `0x2FFC0000`, with the secure part `R0SIZE * 4 KiB` as OP-TEE reads
it and non-secure access to it a `MEMTX_ERROR`.  TF-A sp_min writes the
number of secure pages minus one, so under this model TF-A-configured
SYSRAM is one secure page short: a W5 risk to check against firmware.
Unspecified attributes count as secure on the TZMA ports only (loader
and SDMMC DMA paths), a documented D72 exception; the ETZPC registers,
DECPROT gates and TZC-400 keep treating unspecified as non-secure.
`pyqemu/machines/stm32mp15_etzpc.py` holds the public DECPROT table
(81 assigned indices from OP-TEE/TF-A headers, no private names) and
`RESET_SECURE` (the 13 indices secure at reset).  At the U380 pass only
those 13 reset-secure indices sat behind a `pyqemu-attrs-gate` driven by
the ETZPC deny lines (SVD-name lookup); `qemu:U383` (`bbfbd607b0`) now
gates all 81 assigned indices (W55 note below).  TAMP and BSEC have no DECPROT
index and keep their own register security (`qemu:U373`; user decision
2026-12-25).  The real `tzc400` C device replaces the machine `tzc`
`svd_stub` placeholder in front of the DDR window (filter 0 at
`0xC0000000`, `tzcint` on GIC SPI 4; filter 1 unmapped): DDR answers
DECERR until secure firmware opens the gate keeper.  Tests:
`tests/pyqemu/test_stm32mp157c_secure.py` (IR, built machine and guest
tests, DECPROT open/locks, U361 reset re-drive, TZMA1 guest TLB
invalidation red without invalidate, reset state).  Low follow-ups:
`qemu:U384` (item 4 fixed by `U383`).
Note (2026-12-27, W55): `qemu:U383` (`bbfbd607b0`) closes the G11
all-81 gate map.  `pyqemu/machines/stm32mp15_etzpc.py` adds `SVD_GROUP`
(`:98`) and `svd_names` (`:140`) for the DECPROT peripherals the ST SVD
splits into several blocks (TT_FDCAN: FDCAN1/FDCAN2; ADC: ADC, ADC2,
ADC_common; ETH: ETH_MAC_MMC, ETH_MTL, ETH_DMA); `RESET_SECURE` remains
the 13 indices secure at reset.  `pyqemu/machines/stm32mp157c_dk2.py`
gates all 81 assigned DECPROT indices: `GATED` (`:229`) covers all 81
(6 memory nodes, 72 one-block devices, 3 SVD groups), `GATE_MEMBERS`
(`:231`) lists the blocks behind each gate, and one `pyqemu-attrs-gate`
per DECPROT index sits over the 4 KiB pages of its memory node or
devices; multi-block groups share one gate window (TT_FDCAN
`0x4400e000`+`0x3000` including the CCU, ADC `0x48003000`+`0x1000`, ETH
`0x5800a000`+`0x2000`); `_stub_size` (`:459`) gives a moved `svd_stub`
its block size.  `secure_overrides` (`:491`) fails closed for the pinned
ST SVD: machine_ir defaults `strict_gates=True` and a GATED target the
machine lacks raises `SchemaError` (no silent skip), while the
synthetic/subset SVDs pass `strict_gates=False` explicitly and skip
absent targets; a present member without exactly one MMIO mapping is
always `SchemaError` (U396, `690016b215`).  The synthetic test SVD
builds 19 gates, the ST SVD 81; `tests/pyqemu/test_stm32mp157c_secure.py`
checks USART2 (index 30, resets non-secure) closed by a secure ETZPC
write and reopened `0b01`/`0b10`/`0b11`, DECPROT1..5 cleared closes
every index, and reset restores and re-drives, plus a deterministic
strict-gate failure test over relabelled source ids.  The TT_FDCAN CCU
(0x44010000) is in the pinned SVD and now joins the TT_FDCAN gate
window; only the unmodelled FDCAN message RAM is absent and its gating
is a deferred user decision.  Open follow-ups: `qemu:U395` (RAM DECPROT
targets SRAM1..4/RETRAM now behind MMIO-only attrs gates: TCG code-fetch
slow path, ROM loader silently skips writes, DMA bounce; user decision
needed between attrs gate and TZMA-style IOMMU port, related D59/D60).
Note (2026-12-28, user; `qemu:U395`, `qemu:U402`, `qemu:U404`):
- `qemu:U395` (choice B): RAM DECPROT targets (SRAM1..4/RETRAM, and
  BKPSRAM where applicable) move from the MMIO-only `pyqemu-attrs-gate`
  to a TZMA-style IOMMU port (generalised from the ETZPC TZMA port's
  translate path, driven by the same DECPROT deny lines), with
  both-worlds/secure tests, guest code execution from the gated RAM and
  a measured startup/execution cost.
- `qemu:U402` (choice B): the FDCAN message RAM is pinned from a source
  (RM0436/user-pinned, no invented addresses), modelled and gated in the
  TT_FDCAN window; the full FDCAN peripheral model is a later follow-up.
  Source confirmed 2026-12-28: the pinned OpenSTLinux `stm32mp157c-dk2.dtb`
  catalogue member (`dtb`, sha256 `b46c35a8...`) gives `can@4400e000`
  `reg` = `0x4400e000/0x400` + `0x44011000/0x1400` and `can@4400f000`
  `reg` = `0x4400f000/0x400` + `0x44011000/0x2800` with `bosch,mram-cfg`
  offset `0x1400` for CAN2; the message RAM starts at `0x44011000`, just
  past the current TT_FDCAN gate window (`0x4400e000`+`0x3000`), and the
  overlapping reg sizes need reconciling against RM0436 before wiring.
  Reconciled 2026-12-28 (user + pinned DTB member read): the binding
  uses a shared base (`0x44011000`) with `0x2800` the whole shared 10 KiB
  RAM's boundary and `bosch,mram-cfg` offsets giving the slices
  (CAN1 `0x0`: `0x44011000..0x440123ff`; CAN2 `0x1400`:
  `0x44012400..0x440137ff`), so there is no RM0436 conflict; wired as
  one `0x2800` RAM node behind the TT_FDCAN gate (window `0x4400e000`+
  `0x6000`, page padding `0x44013800..0x44013fff` a decode error),
  with the non-4 KiB RAM size rule relaxed in `qemu:U411`.
- `qemu:U404`: Renode has no ETZPC IAC model (its `st,stm32-etzpc` entry
  is a stub); ETZPC has no interrupt output in RM0436 or the ST SVD, so
  the illegal-access interrupt stays unmodelled and is documented (a
  firewall refusal is a bus error; only TZC-400 `tzcint` is an IRQ).
  The FDCAN controller model and SocketCAN host bridge decision is
  `qemu:U409` (D62 note of the same date).
Note (2026-12-28, implementation of `qemu:U395`, choice B; the signed
text above is unchanged): the port is a fork-local generic device,
`pyqemu-attrs-iommu` (`pyqemu/qemu/pyqemu-attrs-iommu.c/.h`, in the
shared core beside `pyqemu-attrs-gate`), not a change of the ETZPC: the
IOMMU form of the attrs gate, with the gate's inputs (unnamed
deny-secure/deny-nonsecure, named per-direction lines), its reset
clearing and the U361 ETZPC re-drive, so the machine wiring is the
gate's and the ETZPC stays unchanged.  Its translate path is the TZMA
port's (4 KiB granule, one IOMMU index per world, permitted pages
translated to the RAM itself, the rest to a region of the device, every
rule change unmapping both indices).  Because the TCG IOTLB translates
without a direction, a world allowed only one direction (`0b01`
non-secure) goes through a filter region that decides per access, so
that world's reads and fetches are on the MMIO path; the exact DECPROT
semantics are kept.  `pyqemu/machines/stm32mp157c_dk2.py` puts BKPSRAM,
SRAM1..4 and RETRAM (`PORT_MEMORY`) behind `<id>-port` devices
(`PORT_TYPE`): 75 gates and 6 ports on the pinned ST SVD, 14 gates and
6 ports on the synthetic SVD.  `fdcan_mram` stays behind the TT_FDCAN
gate.  Cost: `.agents/knowledge/patterns/stm32mp1-bringup.md` 6.7.

## D66 — IR link-valued properties: DeviceNode.links with typed LinkRef (DX2)
Store: qemu:D66
Signed: 2026-12-24, user
Resolution: Option 2: DeviceNode.links: Mapping[str, LinkRef] with
LinkRef(view=|memory=|device=), exactly one field set, modelled on
ClockRef; optional 'view:<id>' strings accepted as sugar in a
normalization pass. Validator checks the one-field invariant and target id
existence; topological construction creates link targets first.
On sign-off: W2 task implements ViewNode, DeviceNode.links/LinkRef,
FirmwareImage.view in pyqemu/ir.py, pyqemu/construct.py,
pyqemu/overrides.py; verified by pyqemu-ir, pyqemu-construct,
pyqemu-overrides.

## D67 — Multi-CPU board: -smp/accel spelling, generic max_cpus, MTTCG default (DX3)
Store: qemu:D67
Signed: 2026-12-24, user
Resolution: Take as recommended. Typed cpus=N option emitted as -smp
cpus=N,maxcpus=N (no separate max_cpus option in v0; CPU hotplug deferred
to a later task); tcg_thread='single'|'multi'|None emitted as -accel
tcg,thread=; construct derives cpus from the enabled role=cpu IR nodes
with a SchemaError on mismatch. mc->max_cpus raised to a large generic
limit (reference: virt); pyqemu_board_init checks realized CPUs ==
smp.cpus after the hook. MTTCG left at QEMU auto (MTTCG on for Arm when
icount is off), explicit override available; lockstep icount forces RR.
Tests: update tests/pyqemu/test_highlevel.py second-CPU expectation, add
pyqemu-smp-arm under MTTCG and icount RR.
On sign-off: W1 default implements the options, argv, generic max_cpus and
realized-CPU check, removes _MAX_CPUS, adds CPU._connect_gpio_out and the
pyqemu-smp-arm test; CPU hotplug stays deferred.

## D68 — Firmware loading into a chosen view: C loader helper with ELF offset and raw blobs (DX4)
Store: qemu:D68
Signed: 2026-12-24, user
Resolution: Option 1 (recommended), with additional requirements from the
user: pyqemu_board_load(view, ...) C helper in pyqemu-board calling
load_elf_as / rom_add_blob_fixed_as on the chosen view AddressSpace
(keeps QEMU reset reload semantics). It must support raw binary blobs with
a specific address/offset, and ELF images with an extra load address
offset because ELF addresses may not match actual physical
addresses/MMU configuration (e.g. TF-A). FirmwareImage gains view plus
format/offset fields as required.
On sign-off: the pyqemu-board C loader helper (view AS, raw blob
addr/offset, ELF address offset) lands with the W1/W5 loader work; tests
load into a secure-only view and check reset reload.
Note (2026-12-29, user; `qemu:D79`): full-boot firmware loading is owned
by the high-level runtime script and the layered SoC/board definitions,
not by IR `BootSpec(mode='firmware')`/`FirmwareImage` lowering; the
FirmwareImage view/format/offset clause is narrowed to the high-level
loader/media APIs the helper backs (see D79).

## D69 — Direct boot (kernel/initrd/dtb): Python write_rom and DTB fixups instead of arm_load_kernel (DX5)
Store: qemu:D69
Signed: 2026-12-24, user
Resolution: Option 2: implement direct boot in Python - load
kernel/initrd/DTB with write_rom, patch the DTB in Python (/chosen,
initrd, memory), set CPU reset registers (r0/r1/r2/PC) and secondary-CPU
bring-up; no arm-specific C helper. Adds CPU register access at reset and
an FDT writer/patcher to pyqemu; BootSpec.direct carries
kernel/initrd/dtb refs, cmdline, secure_boot, psci_conduit. Accepts parity
cost with hw/arm/boot.c fixup logic as the price of genericity.
On sign-off: W5 direct-boot task implements Python write_rom loading, DTB
fixup, reset register setup and secondary-CPU bring-up, plus the FDT
writer/patcher.
Note (2026-12-28, user; `qemu:U416`):
- **Direct-boot EL3 non-secure entry (choice 1A):** the "no
  arm-specific C helper" rule is narrowed to allow one narrow arm
  target-side hook that calls QEMU's existing
  `arm_emulate_firmware_reset()` when a direct-boot Linux kernel is
  entered non-secure (`secure_boot=False`) on a CPU with EL3 (EL2 if
  present else EL1), the same call `hw/arm/boot.c` makes; it is
  CPU-state emulation, not an `arm_load_kernel`/`arm_boot_info` boot
  helper. `secure_boot=True` keeps the kernel at the highest EL.
- **Reboot image reload (choice 2B):** the direct-boot kernel, initrd
  and patched DTB are reloaded on every system reset (ROM semantics
  matching `arm_load_kernel`'s `rom_add_file_fixed_as`), not written
  once; the reset registers/PC and the EL/secure state are re-applied
  on every reset.
- **Public API (choice 3A):** `CPU.register(n)` and
  `CPU.set_reset_registers(registers, pc=None)` (gdb-stub register
  numbering; construction hook only; values re-applied after each CPU
  reset) and `prepare(..., dtbs=...)` (mapping a catalogue id to its
  compiled DTB for a `SourceRef` direct DTB) are approved public pyqemu
  API.

## D70 — M1 shared RAM: fd|path handoff, migration refusal, explicit code flush on release (DX6)
Store: qemu:D70
Signed: 2026-12-24, user
Resolution: Take as recommended. Machine.add_shared_ram takes fd|path;
memfd implemented now (path raises NotImplementedError until the
Windows/shared-file wave; D60 notes shared file later). The shared region
is unmigrated and migration/snapshot of a machine with shared RAM is
refused with an explicit error. Execution from shared RAM is allowed only
with an explicit flush_code(region)/TB invalidation primitive at a release
point (e.g. M4 release-from-hold gpio or link barrier), not automatically.
On sign-off: W3 (E7/E8 heavy) implements RAM_FD shared_ram, spawn fd
handoff, migration refusal and the explicit flush_code(region) primitive.

## D71 — M2 sync semantics: event-mirrored state by default, synchronous blocking proxy for HSEM-like devices (DX7)
Store: qemu:D71
Signed: 2026-12-24, user
Resolution: Option 3 as recommended: event-mirrored state by default for
doorbell/IPCC/EXTI; a synchronous blocking proxy (mpqemu-style C path
releasing BQL and waiting, QemuCond + link-thread signal) added as a
separate W3 task for marked devices such as HSEM (one owner plus a
synchronous path). M1 bypass rejected because cross-process atomics are
not atomic under icount RR.
On sign-off: W3 (E8 heavy) implements the event-mirrored state device and
the synchronous blocking proxy for HSEM-like devices, covered by the
two-child doorbell/HSEM tests.

## D72 — Attrs across the link: per-port Attrs template plus initiator gate now, optional wire attrs later (DX8)
Store: qemu:D72
Signed: 2026-12-24, user
Resolution: (2)+(3) now, (1) deferred as a separate additive capability.
Per-port Attrs template: LinkPort gains an attrs= configuration on the
serving side (Attrs(secure=..., requester_id=...)); dispatch passes that
MemTxAttrs instead of MEMTXATTRS_UNSPECIFIED. Initiator-side C gate
filters S/NS before the link window (the same gate needed for ETZPC in
D65); link.proto is unchanged. Rule recorded: port attrs are the ceiling;
any future wire attrs may only narrow them and the coordinator clamps.
Later, when a consumer exists (fan-in DMA masters / requester_id, RME
space, debug access, PCIe/SMMU), add capability 'mem.attrs'/1 with a
MemAttrs message (message for presence; the D52 generator forbids
optional) on the mmio/mem messages, coordinator end-to-end capability
check and conformance tests v1 x v2. Rationale: the wire field adds 0-8
bytes to a ~42-byte frame and ~0.5-2 us Python work per relayed round
trip (~1%); the round trip dominates; (1) does not remove the need for
(3).
On sign-off: W3 link-port task adds the per-port Attrs template and
initiator gate; capability 'mem.attrs'/1 stays deferred as a follow-up
decision when a consumer exists.
Amendment 2026-12-24 (user, U357 review): the generic initiator gate
(pyqemu-attrs-gate) clears its deny inputs on system reset, following
the tz_ppc_reset precedent (hw/misc/tz-ppc.c); the security controller
must re-drive its deny line after a reset. The gate filters S/NS from
attrs.secure only; unspecified attrs count as non-secure.
Note (2026-12-25, user): the gate gained per-direction deny inputs
(`qemu:U376`) so DECPROT `0b01` can be expressed exactly; all levels
are or-ed, the reset clears all six, and the per-direction levels
migrate in a `pyqemu-attrs-gate/direction` subsection (sent only while
one is high; `pre_load` clears them).
Note (2026-12-25, W4 final pass): `qemu:U376` (`e656f8b2f3`) landed the
per-direction deny inputs and `qemu:U380` (`7a59d81080`) drives them
from the ETZPC.  One documented exception to D72's rule that unspecified
attributes count as non-secure: the ETZPC's TZMA ports treat
`MEMTXATTRS_UNSPECIFIED` as secure so loaders and DMA masters reach the
memory (as `tz-mpc` does); the ETZPC registers, the DECPROT gates and
the TZC-400 keep unspecified non-secure
(`include/hw/misc/stm32mp1_etzpc.h`).
The machine `SECURE_ONLY` map is ROM only permanently; TZMA and gates
enforce the rest.
Note (2026-12-28, implementation of `qemu:U395`; no new exception):
the DECPROT RAM IOMMU ports (`pyqemu-attrs-iommu`, BKPSRAM, SRAM1..4,
RETRAM) follow this record's rule, like the gates: an unspecified
access is non-secure (`attrs.secure` only).  The "unspecified is
secure" exception stays limited to the ETZPC TZMA ports.  Reset
window (it fits the signed U395 choice B; no new decision): during
the system reset's hold phase, between the ports' clearing
of their deny levels and the ETZPC's re-drive in its exit phase, the
ports are open: the ROM blobs written by `rom_reset()` (registered
after the sysbus tree, so it runs after the ports' hold; the images of
`-device loader,file=`, ELF or raw) reach all six RAMs at every reset,
BKPSRAM at `0b00` included, as the old MMIO gate did not
(`test_reset_loaders`).  The `-device loader,data=` write (a reset
handler registered at the loader's realize, before the sysbus tree)
runs before the ports' hold phase and sees their levels of before the
reset (all low at the first reset).
After the reset an attribute-less access (`address_space_write_rom()`
on a ready machine, a DMA master that sets no attributes) is
non-secure per this record, so it cannot reach BKPSRAM at `0b00` nor
an SRAM the firmware made secure.  Making unspecified accesses secure
on these ports at all times would be a new user decision.

## D73 — dtc provisioning: system dtc with skip, synthetic DTB tests, gated subproject only if needed (DX9)
Store: qemu:D73
Signed: 2026-12-24, user
Resolution: Take as recommended: system dtc found with
find_program('dtc', required: false); tests that need dtc skip when it is
absent; the DTS reader tests build a synthetic DTB with a small stdlib FDT
writer (no binaries in the repo). A gated subprojects/dtc tools=true
option only if CI or target machines cannot install dtc (precedent
pc-bios/dtb/meson.build).
On sign-off: W2 adds pyqemu/dts.py and pyqemu-dts with the synthetic DTB
writer and find_program('dtc', required: false); the gated
subprojects/dtc option only if needed.

## D74 — STM32MP1 boot media, CPU1 bring-up stub and DDR/RCC stubs (DX10)
Store: qemu:D74
Signed: 2026-12-24, user
Resolution: Option 1(a), 2(a') and 3(a), keeping the mask ROM handoff as
close to the original as practical. 1(a): SD/eMMC via a new SDMMC2 C
model (FIFO + IDMA) plus QEMU sd-card/emmc, with official ST STM32MP15x
firmware images (FSBL in BOOT1/BOOT2; QEMU emmc supports
boot-partition-size). 2(a'): a rewritten A32 ROM stub blob loaded at
address 0 via add_rom/write_rom, preserving the ST mask ROM handoff
contract: STM32 v1 image header parse, payload loaded at load_address -
sizeof(header), BootAPIContext written at 0x2FFC0000, r0=0x2FFC0000, TAMP
BKP4 magic 0xCA7FACE1 and BKP5=entry, SGI 8; CPU1 enables GICC
groups/PMR, waits in WFI, reads GICC_IAR (not IFSR), EOI, checks the TAMP
magic and branches to BKP5; CPU0 hands off to the TF-A entry. The user's
private reference stub is not usable unmodified and its CPU1 wake never
worked (SMP unverified), so the rewritten stub must be tested;
start-powered-off + arm_set_cpu_on (2b) is not taken, per the mask-ROM
fidelity requirement. 3(a): svd_stub hooks including the fake DDR
controller ready values (DDRCTRL STAT=1, DBGCAM=0x36000000, SWSTAT=1,
DDRPHYC PGSR.IDONE=1), DDR size aliasing check, RCC ON->RDY / SET-CLR /
RDY bit 31, PWR, TAMP, TZC gate keeper.
On sign-off: W4 adds the svd_stub hook blocks, the SDMMC2 C model and the
ROM stub (rewritten mask-ROM contract); W5 wires the boot handoff and
tests it; manual bring-up check reaches BL2/BL32 then U-Boot.
Note (2026-12-24, user review): target board MP157C-DK2; BL32 is
OP-TEE; prebuilt ST images are used, with the exact OpenSTLinux/TF-A
release and source still to be selected/pinned when the W5 image is
chosen. ROM stub: keep the small rewritten A32 ROM stub for secondary
CPU bring-up / SMP (source kept in tree, build rule emits the
machine-file blob); the machine file parses the STM32 header and
patches the CPU0 entry and writes BootAPIContext (cold boot_action,
auth_status=0x7CFDD351); the CPU1 stub does GICC init, WFI,
GICC_IAR/EOIR and branches on the TAMP magic to BKP5 (not IFSR), with
SGI 8 delivered. This keeps 2(a') and is needed so secondary cores boot
through TF-A to Linux entry. eMMC: hardware partitions (boot1, boot2,
user, RPMB, GPP where present) each backed by file(+offset);
out-of-file/erased reads return 0xFF (erased-flash fill); writes create
sparse holes on Linux and must not extend the file to 4 GiB; when a
partition has no backing file, use a temporary/volatile in-memory
backing and warn the user that the hardware partition is volatile;
RPMB/GPP may be separate files or volatile. SDMMC2: C qdev supporting
FIFO, IDMA single-buffer and IDMA LLI as needed by Linux mmci-stm32,
with correct STA/ICR/MASK semantics. svd_stub: block list RCC, PWR,
TAMP, STGEN, DDRCTRL/PHY, SYSCFG, DBGMCU, RSTSCLRR; unlisted
peripherals return SVD reset values (Renode ApplySVD-style;
confirmed 2026-12-24); D74 ready values/hooks are kept. I2C v2/STPMIC1: very minimal
behaviour driver like the reference Python stub (VERSION=0x21,
MAIN_CONTROL, BUCK2, LDO3, reg 0x33, last-addressed-register read; C
I2C slave on I2C4). Python models ported in W4: BSEC, HSEM, RNG, RTC,
IPCC, TAMP; the M4 second instance runs after A7 boot, not in W4/W5
first boot. Static secure map approved: secure-only at reset for
ROM/SYSRAM/BKPSRAM/TAMP/BSEC etc., derived from DTS secure-status and
ETZPC reset defaults, recorded in alias/L3 overrides or DTS
secure-status.
Note (2026-12-25, user): W4 decisions and confirmations.
- eMMC erased-flash backing (`qemu:U369`): per-partition raw
  `file(+offset)` is the source of truth; reads past EOF and
  filesystem-reported holes return `0xFF`; writes pre-fill unwritten
  portions of touched host pages with `0xFF` at host-page granularity
  (`qemu_real_host_page_size` read-modify-write), sparse, with no
  4 GiB preallocation. The caveat for filesystems without reliable
  hole reporting (and pre-existing sparse images) is documented in
  `docs/system/devices/emmc.rst`.
- RCC is kept as a Python peripheral (`pyqemu.machines.stm32mp1.Rcc`,
  G7 amendment): register hooks cannot link two registers. The other
  svd_stub blocks keep their hooks/ready values; the machine `tzc`
  SVD peripheral stays an svd_stub `TZC_GATE_KEEPER` placeholder
  separate from the TZC-400 C device, which `qemu:U380` wires.
- G11 narrowed: only the ROM is a permanent secure-only mapping;
  SYSRAM, BKPSRAM, TAMP, BSEC and the ETZPC reset-default secure
  peripherals move to gate/TZMA wiring (`qemu:U380`).
- SVD-ALTERNATE-UNRESOLVED warning amending `qemu:U264` confirmed
  (`qemu:U368`; `machine-definition-schema.md` section 3.1.1).
- W4 landed: TZC-400 and ETZPC C devices (`21fa7f1ebd`, U371+U361),
  SDMMC2 C qdev (`d1ce0b51f4`, U370), eMMC partition backing
  (`f15cf84a18`, U369), attrs-gate per-direction inputs
  (`e656f8b2f3`, U376), SVD warning and pin (`627b748c1e`,
  `ca7fdcaf32`) and the MP157C-DK2 machine definition (`319cb955ff`,
  U368). Open at this U377 pass (all landed, final note below): I2C
  v2/STPMIC1 (`qemu:U372`), Python BSEC/HSEM/RNG/RTC/IPCC/TAMP
  (`qemu:U373`), A32 ROM stub/handoff (`qemu:U374`) and gate/TZMA
  wiring (`qemu:U380`).
Note (2026-12-25, W4 final pass): remaining W4 work landed and the
2026-12-25 user decisions are recorded.
- I2C v2 and STPMIC1 (`qemu:U372`, `5d0db15dd0`):
  `hw/i2c/stm32-i2c-v2.c` (7-bit master, CR2/ISR/ICR, repeated start,
  autoend, reload, 1-byte RXDR/TXDR accesses, `VMState` with validated
  `post_load`, master-only, no 10-bit/SMBus/PEC/DMA/timing) and
  `hw/misc/stpmic1.c` (minimal 256-byte I2C slave: `VERSION_SR=0x21`
  read-only, `MAIN_CONTROL`/`BUCK2`/`LDO3`/`0x33`, last-addressed-register
  pointer across transfers, `VMSTATE_I2C_SLAVE`); qtest
  `tests/qtest/stm32-i2c-test.c` with a `TEST_DEVICES` machine covers
  mid-transfer migration; pyqemu machine-class counts follow (99/113).
  Machine wiring on I2C4 is W5.
- Python peripherals (`qemu:U373`, `3a13c1ea19`): BSEC, HSEM, IPCC,
  RNG, RTC and TAMP in `pyqemu/machines/stm32mp1_peripherals.py`
  replace their `svd_stub` blocks.  `PeripheralHandle.vtime_ns` through
  `_peripheral_bind(vclock=)` exposes `QEMU_CLOCK_VIRTUAL` under the
  BQL before each callback (D5); the RTC calendar follows it.  RNG uses
  host entropy (`os.urandom`, injectable source; D5 record/replay note
  above).  TAMP/RTC security follows RM0436 (RM0441/RM0442 same IP):
  open at backup-domain reset except `SMCR` writes, firmware closes via
  `SMCR`; BSEC OTP-SECURED denies with APB SLVERR; HSEM uses the D71
  sync proxy; SPIs: HSEM 125, IPCC 103/104, RNG 133/134, RTC 198/199,
  TAMP 2/197.
- A32 ROM stub and handoff (`qemu:U374`, `7576ad5aef`):
  `pyqemu/machines/stm32mp1_rom_stub.S` at address 0 (CPU0 passes
  `r0=0x2FFC0000` and branches to the patched entry; CPU1 GIC
  group/PMR/SGI 0+8, WFI, `GICC_IAR`/`EOIR`, TAMP BKP4 magic
  `0xCA7FACE1` -> BKP5).  Blob build rule is `build_by_default=false`
  until W5 calls `build()`.  `pyqemu/machines/stm32mp1_boot.py` parses
  and checksums the STM32 v1 header, writes the 160-byte D74/G2
  BootAPIContext (public TF-A STM32MP15 148-byte layout documented
  separately), and loads stub at 0, image at `load_address - 0x100` and
  context at `0x2FFC0000`.  User decision: keep
  `auth_status=0x7CFDD351` per D74/G2 and verify against the pinned
  TF-A/OP-TEE image in W5 (current TF-A STM32MP15 spells
  `AUTH_NO=0`); D68 view loader remains W5; signed-image checksum
  tolerance is a W5 risk.
- TZMA/TZC-400 and secure map (`qemu:U380`, `7a59d81080`):
  see the D65 final note; the user decisions (R0SIZE 4 KiB pages as
  OP-TEE / TF-A sp_min pages-1 W5 risk, unspecified attrs secure on the
  TZMA ports only as a D72 exception, DECPROT gates (13 reset-secure at
  the U380 pass; all 81 assigned indices since `qemu:U383`,
  `bbfbd607b0`), real `tzc400` wired with DDR DECERR until firmware opens
  it, TAMP/BSEC own-register security) are recorded there.
- Catalogue no-vendoring allowlist (`qemu:U389`, `4154deb23a`):
  `tests/pyqemu/test_catalogue.py` allows `catalogue.toml`,
  `meson.build`, `*.py` and `*.S` under `pyqemu/machines`, rejects any
  other file or directory, and still checks allowed files against the
  pinned input sha256s (with rejection tests).
- RTC PRER and write rules (`qemu:U391`, `efc6ef50a3`):
  `ck_spre = rtcclk_hz / ((PREDIV_A+1)*(PREDIV_S+1))` in exact RTCCLK
  ticks; explicit SSR shadow-valid flag (year-2000 calendar, SSR resets
  to 0); two-RTCCLK `RSF`/shadow copy with `BYPSHAD` re-sync; WPR not
  re-locked by a system reset (RM0436 50.3.9); WUTR writable only with
  `WUTE=0`; documented two-write `PRER` HAL simplification; `WUCKSEL`
  and `WUTR` wakeup periods; `rtcclk_hz` injection kept for pure tests.
- RCC->RTC clock ports (`qemu:U393`, `90541e25be`, user decision: a
  real RCC clock model, not a fixed clock): Python peripheral
  `CLOCK_INPUTS`/`CLOCK_OUTPUTS`, `set_clock`/`clock_hz`/`clock_changed`,
  `add_peripheral(clocks=)`, IR `ClockRef` lowering; RCC_BDCR
  RTCSRC/RTCCKEN/RTCDIV/LSE/LSI/HSE (whole Hz), RTCSRC write-once until
  VSWRST/backup reset with the SVD read-only mark kept; RTC consumes
  `rtc_ck` dynamically with exact phase across rate changes; with the
  reset-gated clock calendar/SSR/wakeup/RSF stop, INITF stays 0,
  TR/DR/PRER writes are refused and no timer is armed.  `handoff_boot`
  does not program `RCC_BDCR`: a W5 boot without TF-A must program RCC
  first (W5 risk).
- Peripheral timer facility (`qemu:U386`, `158ce870b8`) and
  machine-ready keep-timer (`qemu:U392`, `44f73a364a`): see the D44
  amendment; low follow-ups `qemu:U390`; `qemu:U388` is closed
  (`d45cb95925`, exit-phase IRQ re-drive).
- Open follow-up nodes: `qemu:U381` (U368 low nits), `U384` (U380 low;
  item 4 fixed by `U383`), `U385` (U374 low), `U390` (timer facility low
  and U391 low doc nits), `U394` (RCC->RTC low: VSWRST write drops
  other bits, clock range above ~2 GHz doc, tuple/list check, WUTWF
  gated, rtc_hz constants, `_realize` vtime, RCC_RDLSICR/RTCDIVR reset
  and LSI confirmation, VSWRST backup regs, DBP/TZCR/LSECSSD, W5
  handoff RCC program, MAINTAINERS) and `U395` (RAM behind MMIO-only
  attrs gates; user decision needed).  Closed on 2026-12-28: `U378`
  (`317e13f4c8`), `U379` (`3109fb9740`), `U382` (`b7e626c551`), `U388`
  (`d45cb95925`) and `U396` (`690016b215`).  `qemu:U383` (all-81 DECPROT
  gates) is closed with `bbfbd607b0`.
- W5 risks: `auth_status` vs TF-A `AUTH_NO=0`, signed-image checksum
  tolerance, D68 view loader, RCC reset-domain/LSI confirmations,
  `handoff_boot` RCC program, TZMA1 `R0SIZE` TF-A sp_min pages-1.
Note (2026-12-28, user, choice A; `qemu:U398` for W5 `qemu:U375`): the
W5 prebuilt image (G1) is pinned: ST OpenSTLinux Starter Package 7.0.0
for STM32MP1 (`FLASH-stm32mp1-openstlinux-6.18-yocto-wrynose-mpu-v26.11.06.tar.gz`,
Yocto wrynose, Linux 6.18.37, st-image-weston; sha256
`4f70ec442d8e5caf13c56c906fd115ebd127c06862e2535658f3b840d3a09b38`,
1174220502 bytes; licence record
`https://wiki.st.com/stm32mpu/wiki/OpenSTLinux_licenses`). It is the
`firmware` catalogue entry `stm32mp1-openstlinux` with the
STM32MP157C-DK2 OP-TEE SD-card boot set as pinned members (roles
`fsbl`, `fw-config`, `fip`, `fip-manifest`, `optee-header`,
`optee-pager`, `optee-pageable`, `uboot`, `uboot-dtb`, `kernel`,
`kernel-zimage`, `dtb`, `metadata`, `flashlayout`, `bootfs`,
`vendorfs`, `rootfs`, `userfs`); W5 takes the images from
`InputCache.members`/`member` (D22 note of the same date). The archive was
downloaded manually (ST login) and is seeded in the user state cache;
not vendored. The W5 risks above are to be checked against this image.
Note (2026-12-28, user; `qemu:U394` item 9, `qemu:U385` item 4):
- `qemu:U394` item 9 (choice A): `handoff_boot` stays faithful to the
  mask ROM and does not program `RCC_BDCR`; reset leaves the POR values
  (RTC unclocked).  The optional D69 direct-boot path programs
  `RCC_BDCR` together with TZC/RCC (see `qemu:U405`); the W5 chain
  through TF-A relies on firmware programming RCC.
- `qemu:U385` item 4 (choice A): keep strict STM32 v1 payload-checksum
  verification.  The pinned W5 FSBL
  (`tf-a-stm32mp157c-dk2-optee-sdcard.stm32`, 229835 bytes) has header
  checksum `0x007b21eb` equal to the payload byte sum and 0 trailing
  bytes, so it passes strictly; no signed-image relaxation is added
  unless a future pinned image fails.
Note (2026-12-28, user; `qemu:U405`, `qemu:U406`):
- `qemu:U405` (a2 + b2): a2 — TZC-400 filter 1 (the second DDR port used
  by non-CPU bus masters) stays unmapped and is documented as
  filter-0-only (the CPU path) until a non-CPU DDR master is modelled
  (deferred node `qemu:U420`).  b2 — the optional D69 direct-boot path
  programs the TZC-400 (gate keeper, DDR region configuration and
  `ACTION`) and the RCC (`RCC_BDCR` and the RCC bits the path needs)
  before touching DDR; the generic D69 direct-boot lowering is
  `qemu:U416` and the DK2 TZC/RCC programming is `qemu:U417` (blocked by
  U416); see D69.
- `qemu:U406` (a): the TZMA1 `R0SIZE` pages-1 mismatch against TF-A
  sp_min is carried into the W5 firmware run (`qemu:U375`); verify
  against the pinned ST OpenSTLinux TF-A sp_min; no model change now.
Note (2026-12-30, `qemu:U469`): the D74 3(a) ready list is extended,
not changed: `ready_overrides` now also sets DDRPHYC `ZQ0SR0` to
`0x8000014A` (ZDONE set, ZERR clear), because the pinned TF-A BL2
`stm32mp1_ddrphy_init` reads it at `0x5A004188` and fails without it
(with the SVD reset value BL2 panicked at `0x2ffecb21`, `qemu:U468`;
`qemu:U469` fixes it).  Pinned SVD v1.7 facts: `DDRPHYC_ZQ0SR0`
at offset `0x188`, reset `0x14A`, `ZCTRL` bits 20:0, `ZERR` bit 30,
`ZDONE` bit 31; the ready value keeps the reset bits and asserts
`ZDONE` without `ZERR`.  No signed D74 value was modified; `qemu:U469`
also added the register to the synthetic SVD fixture and the IR reset
and runtime read checks.  With it the opt-in BL2 boot reaches
`Memory size = 0x20000000 (512 MB)` and `BL2: Booting BL32`, then
OP-TEE's early console (`qemu:U470` records the next stop).

## D75 — Multi-core lockstep icount shift: declare(..., cores=N) total-rate shift now, adaptive later (DX11)
Store: qemu:D75
Signed: 2026-12-24, user
Resolution: Option 2 now, option 3 afterwards (user leaning).
Coordinator.declare gains cores=N and the shift is computed from the
total peer rate hz*N (default cores=1, backwards compatible), documented
as an approximation; board passes cores from the CPU count. Adaptive
shift (3) is recorded as a follow-up task, not in the first cut. Recorded
as an amendment to the synchronization design (D5).
On sign-off: W3 E10 adds cores=N to Coordinator.declare and shift from
the total rate; the adaptive shift (option 3) is a follow-up task.

## D76 — STM32MP157 SVD provenance: official ST v1.7 (Apache-2.0), metadata-pinned, local copy gitignored (DX12)
Store: qemu:D76
Signed: 2026-12-24, user
Resolution: Option 1: official ST SVD v1.7 with
SPDX-License-Identifier: Apache-2.0, no vendoring; local copy gitignored
for testing. The ST zip
https://www.st.com/resource/en/svd/stm32mp1-svd.zip cannot be downloaded
directly from this environment; the ST v1.7 file is pinned from the
third-party mirror fullyautomated/st-svd at commit
68cdcb4b913ad356422034f1965d9d287395f12a, sha256
141e7a4fdb0438bf4ea9fe41439d9f8e7a834021896c22d4ef22a11c8c9ed14f
(Copyright 2024 STMicroelectronics, extracted from STM32CubeIDE; 5123859
bytes). If a manual ST zip download contains the same v1.7 file, record
the ST URL alongside. Catalogue entry records source, commit/sha256 and
licence (Apache-2.0) per D22; the SVD is not vendored. Survey note:
antmicro STM32MP157x.svd.gz equals ST v1.6 without a licence header
(sha256 b92adf02c84a767a27ac1f7bbfe571ea970a291a289050095fe4a01bff18fdbb),
rejected in favour of v1.7.
On sign-off: W4 records the ST v1.7 SVD source metadata in
pyqemu/machines/catalogue.toml (gitignored local test copy) and the
SVD/DTS cross-check.
Note (2026-12-24, user review): amended — the official ST zip is the
chosen source for now, instead of the mirror; the mirror pin above is
no longer the chosen source. Official URL is
https://www.st.com/resource/en/svd/stm32mp1-svd.zip. The user downloaded
it manually (2026-12-24): exact ST zip sha256
`f758a3f2f8c734812850086e0894035efdea39a9ff2266a6c8996d16970a6897`,
size 1257897 bytes, containing
`STM32MP1_svd/STM32MP1_svd_v1.1/STM32MP157x.svd` (ST v1.7,
SPDX Apache-2.0; sha256
`141e7a4fdb0438bf4ea9fe41439d9f8e7a834021896c22d4ef22a11c8c9ed14f`,
size 5123859 bytes, identical to the mirror hash below). The zip is
kept locally in the gitignored `.cache/stm32mp1-svd.zip`, the extracted
SVD in the gitignored `.cache/STM32MP157x.svd`, both outside tracked
files; the extracted SVD is also seeded into the user state cache
(`~/.local/state/qemu/inputs/sha256/141e7a4f.../STM32MP157x.svd`). No
SVD is vendored; W4 pins the metadata in
`pyqemu/machines/catalogue.toml` per D22/D76.
Note (2026-12-25, user): pin landed (`ca7fdcaf32`): the
`stm32mp157-svd` catalogue entry records the ST zip sha256
`f758a3f2f8c734812850086e0894035efdea39a9ff2266a6c8996d16970a6897`
(1257897 bytes), the extracted member `STM32MP157x.svd` v1.7 sha256
`141e7a4fdb0438bf4ea9fe41439d9f8e7a834021896c22d4ef22a11c8c9ed14f`
(5123859 bytes, Apache-2.0), and `pyqemu.catalogue` cannot extract
archive members, so the cache is seeded with the extracted file or
`local=` is passed; the metadata stays non-vendored. The
SVD-ALTERNATE-UNRESOLVED warning amending `qemu:U264` is confirmed
(`627b748c1e`; `machine-definition-schema.md` 3.1.1) and the
MP157C-DK2 machine definition (`319cb955ff`) imports the pinned SVD,
with a synthetic test SVD in `tests/pyqemu/test_stm32mp157c_dk2.py`.
Note (2026-12-25, W4 final pass): the no-vendoring test allows the
machine build glue and ROM stub source under `pyqemu/machines`
(`qemu:U389`, `4154deb23a`): `tests/pyqemu/test_catalogue.py` accepts
only `catalogue.toml`, `meson.build`, `*.py` and `*.S` there, rejects
any other file or directory, and still checks every allowed file
against the pinned input sha256s.  No SVD or firmware is vendored.

## D77 — pyqemu CAN: FDCAN behaviour model plus SocketCAN host bridge
Store: qemu:D77
Signed: 2026-12-28, user
Resolution: Option 1 (recommended package) with the recommended
sub-choices. O1: a C qdev Bosch M_CAN core in `hw/net/can/` plus a thin
STM32 FDCAN wrapper (`link<MemoryRegion>` mram + `mram-offset`,
`canbus` link, 2 IRQs, kernel clock input, vmstate). O2: host bridge
stage A = the existing C `can-host-socketcan` with fixes, then stage B
= a C `can-host-pyqemu-link` on the reserved `PORT_CAN` + coordinator
`CanSegment` + coordinator Python stdlib `AF_CAN` bridge. O4 virtual ACK
success with no peer; O5 Tx completes at once; O6 model migratable,
host/link blocks migration; O8 `can_socketcan` fixes upstream first;
O9 deliver host frames while paused; O10 DK2 FDCAN1/FDCAN2 unconnected
by default; O11 TTCAN stubbed; O12 new public `Machine` CAN API
(`add_can_bus`/`add_can_host`, a `CanBusNode` + typed `canbus` LinkRef,
spawn overrides). O7 target: GD32A4xx plus STM32MP1; the GD32A4xx CAN IP
is not verified (the GD32A490 datasheet lists CAN 2.0B, not M_CAN), so
the target-independent layers (`can-bus`, `CanSegment`,
`can-host-pyqemu-link`, SocketCAN bridge) are built for reuse across
hardware/emulations, the M_CAN core serves STM32MP1 and any M_CAN IP,
and a GD32A4xx CAN controller model waits for its pinned manual/SVD.
O3: the CAN payload encoding inside `STREAM_DATA` on `PORT_CAN` (a D6
convention change) is deferred to a short sub-decision before stage B; a
proposed layout will be put to the user.
On sign-off: stage A docs (qemu:U422), C M_CAN core + STM32 FDCAN wrapper
(qemu:U423), `can_socketcan` fixes (qemu:U424), pyqemu CAN API + DK2
FDCAN wiring (qemu:U425), stage B link/segment/AF_CAN bridge (qemu:U426,
after O3). The design note is `.agents/knowledge/patterns/pyqemu-can.md`.

Note (2026-12-28, user; `qemu:U423`-`U425`, `qemu:U427`, `qemu:U429`):
- O3 decided (2026-12-28, user): the STREAM_DATA CAN payload encoding on
  `PORT_CAN` is the fixed 72-byte little-endian frame identical to
  QEMU's `qemu_can_frame` / SocketCAN `canfd_frame`: u32 `can_id` (bits
  0-28 id, 29 ERR, 30 RTR, 31 EFF), u8 `length` (0..8 classical CAN,
  0..64 CAN FD; 0 for RTR/error), u8 `flags` (0x01 BRS, 0x02 ESI, 0x10
  TYPE_FD), 2 reserved zero bytes, `data[64]` zero-padded.  The receiver
  rejects a payload length other than 72, `length` > 8 without TYPE_FD
  or > 64 with TYPE_FD, and unknown flag bits, as D6 `ERR_MALFORMED`.
  Classical CAN (max 8 data bytes) and CAN FD (max 64) pass; J2534/ISO-TP
  diagnostic traffic rides as sequences of individual CAN/CAN-FD frames
  (multi-frame reassembly happens above the bridge); CAN XL (up to 2048
  bytes) is out of scope (never enabled, `ensure_xl` rejected; a future
  XL encoding would be a new convention).
- U425 public API naming accepted as implemented (2026-12-28, user):
  `Machine.add_can_bus`/`add_can_host`, `CanBus`/`CanHost`,
  `CanHostSpec`, `CanBusNode`, `MachineIR.can_buses`, `LinkRef.can_bus`,
  `error_frames`, default host object id `<bus>-host<N>`, str-override
  bus id `can-<ifname>`, `valid_can_ifname`/`LINK_KINDS` exposed.
- Stage A shipped: C M_CAN core + STM32MP1 FDCAN wrapper + qtest
  (`d4ededd02e`, `bc2453063d`), `can-host-socketcan`
  ensure-fd/error-frames/down-retry/non-blocking/connected-guard
  (`077b86a1aa`, `9f285b5d9f`), pyqemu CAN API/IR/overrides + DK2
  FDCAN1/FDCAN2 wiring (`c67541b6fb`, `64432707fd`).  Remaining
  follow-ups: `qemu:U430` (NBTP/TEST/TTCAN lows), `qemu:U431` (D77 O6
  migration blocker for CAN host/link), `qemu:U432` (pxdgen manifest
  for `object_interfaces.h`/`id.h`), `qemu:U433` (CAN docs update),
  stage B `qemu:U426` after O3.

Note (2026-12-29, user; `qemu:U426`, `qemu:U434`-`U436`):
- U426 stage B shipped: `9894203733` (net/can: add
  can-host-pyqemu-link and PORT_CAN frame codec), `d732b382d9`
  (pyqemu/link: add CAN segments and SocketCAN bridge), `26949a5e5a`
  (tests/pyqemu: exercise can-host-pyqemu-link end to end).
- Sign-off 2026-12-29 ("U426 defaults"):
  - QAPI: ObjectType member `can-host-pyqemu-link` (guarded by
    `CONFIG_PYQEMU_LINK`, feature `unstable`) plus
    `CanHostPyqemuLinkProperties`; no `x-` prefix.  Created late in
    `system/vl.c` after `-chardev` (the rng-egd pattern).
  - Export `CanSegment`, `SocketCanBridge` and `CanFrame` from
    `pyqemu.link` (follow-up `qemu:U436`).
  - O3: RTR/error frames are normalized on send to length 0/zero data,
    so error-frame detail bytes are dropped on the wire;
    `error_frames=True` passes only the ERR class bits in `can_id`.
- Design facts: `can-host-pyqemu-link` is a user-creatable QOM
  can-host with the inherited `link<can-bus>` `canbus` property and a
  chardev D6 session on `PORT_CAN` (properties `chardev`, `peer-id`,
  `port`, `auth`, `token-secret`, `heartbeat-ms`, read-only `status`),
  one 72-byte O3 frame per `STREAM_DATA`, a bounded non-blocking TX
  queue, a migration blocker (O6) added on connect and removed on
  failure/disconnect/finalize, and read-only status counters.  The
  coordinator `CanSegment` (`Coordinator.add_can_segment`, `attach`,
  `attach_socketcan`) has per-segment locking, one bridge per
  interface name per segment, a closed/ENODEV bridge removed so the
  interface name can be re-attached, and an explicit
  `EthSegment._close`.  The Python `SocketCanBridge` uses stdlib
  `AF_CAN`: host-order kernel structs against the little-endian wire,
  `ensure_fd`, `ensure_xl` rejected, error frames dropped by default,
  `recv_own` off, `ENETDOWN` keeps the socket with an `IFF_UP` probe
  and one down/up log, `ENODEV`/`ENXIO` close the bridge, and the
  reader thread runs in the coordinator process.  The live `vcan0`
  bridge test skips unless the interface exists and is `IFF_UP`.
- Follow-ups: `qemu:U434` (U431 lows), `qemu:U435`
  (`can-host-pyqemu-link` duplicates ~500-600 lines of the
  `net/pyqemu-link.c` session engine), `qemu:U436` (export
  `CanSegment`/`SocketCanBridge`/`CanFrame` from `pyqemu.link`, this
  sign-off).

## D78 — STM32MP1 DK2 direct boot: direct-boot machine variant
Store: qemu:D78
Signed: 2026-12-29, user
Resolution: Option 5 (direct-boot machine variant) with the defaults.
The high-level STM32MP157C-DK2 machine definition takes a direct-boot
mode/run profile and assembles an IR variant with the DDR as plain RAM
at 0xC0000000 in system memory (no TZC firewall in the direct-boot
variant; the normal machine keeps the TZC), the ETZPC/peripheral
security pre-opened for non-secure Linux as a hardcoded direct-boot
profile (the ROM/secure-only permanence stays), and RCC/clocks and
`RCC_BDCR` (LSEON+RTCCKEN+RTCSRC=LSE, `0x00110021`) pre-configured in
the machine definition construction path. The generic D69 direct-boot
lowering stays unchanged (largest system RAM, `write_rom` loads
reloaded on reset, DTB patch, reset registers/PC, Arm firmware-reset EL
drop, PSCI conduit + `/psci`); no new `DirectBoot` schema fields and no
declarative reset-time register list. The SOC/peripheral IR remains
reusable and the high-level run script selects the direct-boot variant
(like `build(can=...)`). QEMU's PSCI emulation covers the standard
TF-A services only in direct-boot mode (firmware boot unaffected); ST
SIP SVC and OP-TEE services are not emulated — attempt a kernel boot
first and add a direct-boot-only mock SMC handler only for ST SIP
calls actually observed.
On sign-off: qemu:U417 implements the direct-boot variant, profile and
tests; the D78 design record is `.agents/decisions.md`.

## D79 — W5 full-boot firmware loading: layered SoC/board/script definitions and unified loader API
Store: qemu:D79
Signed: 2026-12-29, user
Resolution: The high-level runtime script owns firmware loading and
interconnect; there is no `BootSpec(mode='firmware')`/`FirmwareImage`
IR lowering (D68's view/format/offset clause is narrowed to the
high-level loader and media/target APIs, and direct boot stays the
IR/D69 path). Machine definitions are layered: a SoC file holds a
constructor for a specific SoC or SoC family; a board file imports SoCs
and provides a board-level constructor (e.g. STM32MP157C-DK2); the
high-level runtime script assembles boards, interconnects and loads
firmware. The board exposes its device instances (SD/eMMC, embedded
flash) and unified firmware-loading APIs whose only difference is
direct vs full mode (direct only where supported). For SD/eMMC, firmware
is loaded by calling the API of the eMMC/SD instance exposed by the
board; for targets with embedded flash, by that target's API. The
`pyqemu_board_load` C helper (view AS, raw address/offset, ELF
load_address_offset, reset reload) is the underlying primitive.
On sign-off: qemu:U442 implements the D68 C helper and high-level
loading primitive; qemu:U446 implements the SoC/board layering and
unified board/media load APIs.
Note (2026-12-29, user): the U446 public API names/semantics were
signed after review — `pyqemu.firmware` (`Loaded`, `FirmwareLoad`,
`FirmwareTarget`, `MemoryTarget`, `MediaTarget`, `GptPartition`,
`Board`, `MODES`), `pyqemu.machines.stm32mp157` (`soc_ir`, `SdSlot`,
`direct_boot_overrides`, `direct_rcc_construct`), `dk2.construct` /
`Dk2Board` (`secure`, `nonsecure`, `system`, `sdcard`, `console`) and
`build(firmware=)`. Semantics accepted as implemented: board reachable
inside the construction hook (hook-only under spawn), `direct=` and
`firmware=` combinable, `MediaTarget.load` writes immediately and
persists, `format=` required, `kind='flash'` contract only,
`Dk2Board.sdcard` is None when no card is configured. Landed as
`9dcba43b77`.

## D80 — pyqemu console transport and terminal UI
Store: qemu:D80
Signed: 2026-12-29, user
Resolution: Console option A: a STM32MP15 UART attached to a separately
running chardev/pty/socket/file. The chardev/pty primitive is enough for
initial bring-up and debug and lands now; a richer terminal UI is later:
options kept open are tmux protocol (so a remote terminal such as
iTerm2 can auto-create tabs/windows), an embedded own TUI (possibly in
parallel), or a simple Python GUI with tabs. The pty/socket primitive
must let those be added without rework.
On sign-off: qemu:U443 implements the UART model and chardev/pty/socket
plumbing; any terminal UI is a follow-up.

## D81 — W5 SD/eMMC boot media backing: qcow2, regeneration trigger and write persistence
Store: qemu:D81
Signed: 2026-12-29, user
Resolution: Use qcow2 for the generated SD/eMMC boot media backing,
reusing QEMU's existing qcow2 format and block layer: unallocated clusters
handle gaps. The backing is generated from a layout in the target script
(pinned stm32mp1-openstlinux catalogue members + partition offsets), with
a content-keyed manifest (member sha256s + layout version + generator
version) that triggers regeneration on mismatch and an explicit regenerate
flag; generated media is cache-local and never committed. Guest writes
persist in the working qcow2 image unless an overlay/fresh run is
requested; SD/eMMC firmware loading goes through the media instance API
(D79).
On sign-off: qemu:U444 implements the generator, regeneration trigger and
qcow2/block plumbing; qemu:U446 consumes it in the board media API.

## D82 — pyqemu launcher CLI and target script process model
Store: qemu:D82
Signed: 2026-12-29, user
Resolution: Option 1: a thin Python launcher `pyqemu <target.py> [args]`
sets the environment (build pyvenv/extension path, state/cache dirs,
logging/terminal setup) and executes the target Python script; the script
instantiates machines through the existing high-level API. D1/D23 remain:
`Machine.local` for single-machine tests, `Machine.spawn` + Coordinator
for multi-machine/real runs; the launcher adds no new process semantics.
On sign-off: qemu:U445 implements the launcher.

## D83 — STM32MP15 console UART FIFO/interrupt mode for Linux tty
Store: qemu:D83
Signed: 2026-12-29, user
Resolution: Option 1: extend the reuse of `stm32l4x5_usart` with an
STM32MP15 USART subtype (the CR1..TDR registers at 0x00..0x28 and the
ISR/ICR bits match) before the W5 Linux userland/interactive-tty gate:
FIFOEN; TXFTIE/RXFTIE; ISR TXFT/RXFT/TXFE/RXFF and RTOF raised on RX
(no baud timing); configurable FIFO depth; PRESC; HWCFGR/ID values;
MP15 reset ISR 0xC0. Polling mode stays the default for TF-A/OP-TEE/
U-Boot/earlycon. It gates only the Linux tty/userland step, not U446 or
the initial bring-up.
On sign-off: qemu:U450 implements and tests the MP15 USART subtype;
keep the pyqemu-console tests passing.
Note (2026-12-29, user): option A chosen for HWCFGR1 — adopt RM0436
53.8.15/53.8.16: `HWCFGR1 = 0x4011X11X` (`0x40111111` for USARTx,
`0x40110110` for UARTx; DK2 UART4 is a UART instance, `usart=False`),
with the FIFO size fields (`CFG8`/`CFG1`) following `fifo-depth`;
`HWCFGR2` stays `0x14` (RM0436 confirms). RM0436 values come from an
unofficial PDF conversion, not checked against the ST PDF or real
silicon.

## D84 — DK2 SD card controller: SDMMC1 (microSD) vs SDMMC2 (Wi-Fi SDIO)
Store: qemu:D84
Signed: 2026-12-29, user
Resolution: Option 1: wire SDMMC1 as the DK2 microSD card controller
(`mmc@58005000`, GIC SPI 49, `cd-gpios` in the pinned DTB); SDMMC2
(`mmc@58007000`, non-removable, `wifi@1` `brcm,bcm4329-fmac`) is the
Wi-Fi SDIO controller and stays an `svd_stub` until Wi-Fi is modelled.
The W5 task's "SDMMC2" referred to the `st,stm32-sdmmc2` IP compatible
string, not the controller instance. Follow-ups for real boot on
SDMMC1: IDMA memory attributes / `dma-memory` link, `sdmmc1_k` RCC
kernel clock, and the card-detect GPIO (PA7 active low).
On sign-off: qemu:U444's SDMMC1 wiring stands; the follow-ups are
tracked as debt/finding nodes.
Note (2026-12-29, user): the pinned DTB's `cd-gpios` is GPIOB pin 7
(phandle 0x2a `gpio@50003000`, flags 0x11 active-low pull-up), not PA7;
PB7 replaces PA7, and card detect is modelled by the SDBus
`card-inserted` + GPIOB path in qemu:U455 (see the U451 entry below).

## D86 — W5 media: in-house qcow image manipulation and media serving API
Store: qemu:D86
Signed: 2026-12-29, user
Resolution: Option 1 (user direction; supersedes D85's qemu-img
options): build a reusable in-house image/media layer in pyqemu — C
helpers in the shared core wrapping QEMU's block/qcow2 code (create
with size/backing, read/write ranges, close, overlay/snapshot),
exposed through Cython/Python as an image API, with the same block
layer serving media via Drive/`add_drive`. The W5 SD/eMMC generator
creates/populates the qcow2 card through this API (unallocated clusters
for gaps), with no external `qemu-img` subprocess and no PATH/
`PYQEMU_QEMU_IMG` fallback. Keep the pure-Python layout/manifest/
regeneration check; generation runs where the extension/block layer is
live (construction hook before the drive is opened, or a pyqemu helper
context that initializes the block layer). Keep the D84 SDMMC1 wiring,
the pinned flashlayout TSV rules and ST `create_sdcard_from_flashlayout.sh`
cited by in-archive path + sha256 (MIT, rules only), UUIDv5
deterministic GUIDs, 14338 MiB default card size and the unpinned-member
error. Present the exact image API names/signatures for user review.
On sign-off: qemu:U444 is reworked to use the in-house image API and
drops `qemu-img`; qemu:U446 consumes the media API.
Note (2026-12-29, user): the image API names/signatures were approved
after review — Python `Machine.create_image`, `Machine.open_image`,
`Image` (read/write/flush/allocation/close), `Drive` (plus
`allocation()`), `check_media`/`generate_media`/`create_overlay`/
`dk2.generate_sdcard`/`dk2.build(sdcard=)`; C
`pyqemu_board_image_create`, `blockdev_add`/`blockdev_del`,
`block_length`/`pread`/`pwrite`/`flush`/`allocated`; Cython
`_image_create`, `_blockdev_*`, `_block_*`. Creation errors are
`QEMUError` without poison; `add_drive`/`open_image` in the construction
hook poison (D26).

## U451 — STM32MP157 SDMMC1 W5 gaps: generic IR link, kernel clock, card detect and IDMA attrs
Store: qemu:U451, qemu:U453, qemu:U454, qemu:U455, qemu:U456, qemu:U458
Signed: 2026-12-29, user
Resolution: (1) IDMA `dma-memory` link (option a): wire the host's QOM
link through the generic `DeviceNode.links` with `LinkRef(view=...)` /
`LinkRef(memory=...)`, the SoC choosing `SDMMC_DMA_VIEW = 'nonsecure'`
(implemented in `f868d9b9e2`). (2) `sdmmc1_k` kernel clock (as
recommended): uniform qdev `kclk` input on `stm32mp1-sdmmc`, RCC
`sdmmc1_k`/`sdmmc2_k` clock outputs/gates (`RCC_KERNEL_GATES`,
`RCC_MP_AHB6ENSETR` bits 16/17 at HSI 64 MHz; bus clock gating not
modelled), wired via the generic qom `clock_in` (implemented in
`21593ad797`); a missing qom `clock_in` name is a `SchemaError`.
(3) Card detect: the pinned DK2 DTB `mmc@58005000` `cd-gpios` is phandle
0x2a (`gpio@50003000` = GPIOB) pin 7, flags 0x11 (PB7, active low,
pull-up) — PB7 replaces the earlier PA7 note in D84 — and RM0436 SDMMC
has no card-detect input/status. Option (b): a pl181-style
`card-inserted` output on `SDBus` plus a GPIOB model wired to PB7
(generic, truthful for insertion/removal); qemu:U455 implements it.
(4) IDMA attributes: keep the generic `dma-memory` link with the IDMA's
unspecified `MemTxAttrs` (TZMA1 takes them as secure, TZC-400 as
non-secure NSAID 0); the exit gate qemu:U458 verifies SDMMC1 IDMA
through real TF-A's TZC during W5 bring-up, and if it fails the generic
per-master `MemTxAttrs` follow-up in qemu:U456 is executed before U375
closes.
On sign-off: qemu:U453/U454 implemented and integrated; qemu:U455
implement the SDBus `card-inserted` + GPIOB (PB7) path; qemu:U458 gate
U375; qemu:U456 only on gate failure. Keep the mechanisms generic
(shared IR/construct/board), with SoC/board values in the SoC/board.

## D87 — U375 W5 STM32MP1 boot-chain bring-up choices
Store: qemu:D87
Signed: 2026-12-29, user
Resolution: Choices for the W5 STM32MP1 full boot chain from the stage-0
analysis (qemu:U459) of the pinned OpenSTLinux 7.0.0 image. D1 is not a
decision: keep strict STM32 v1 checksum checking (the pinned FSBL is
unsigned and its checksum 0x7B21EB passes; no tolerance flag).
D2(a): the DK2 board carries a `BOOT_CONTEXT` constant
(`boot_interface_selected=1` SD, `boot_interface_instance=1` SDMMC1)
passed by `boot_handoff` (`context=` passthrough); the SoC/default
`boot_api_context` values stay unchanged, since SD vs eMMC is a board
choice. D3: the STM32MP1 handoff keeps `auth_status=0x7CFDD351` (D74/G2)
for unsigned images; signed images are assumed valid for now — no ROM
signature verification (the ROM is not emulated); optional ECDSA
verification is recorded as debt qemu:U464. D4: keep the 160-byte
BootAPIContext; record the pinned-BL2 binary evidence as BSD-3 facts:
interface at 0/2, `boot_action` at 0x4C, `auth_status` at 0x58, boot
partition at 0x90; nothing past 0x93 is read. D5(a): keep the one-shot
debug writes for S1; revisit reset-reloaded `Machine.load` loading by S4
(when OP-TEE overwrites SYSRAM and resets become useful). D6: add a
generic `pyqemu.firmware.MaskRomTarget` load target: target `'rom'`
(`Dk2Board.rom`, `FirmwareLoad` target `'rom'`, format `'stm32-v1'`) with
the STM32MP1 adapter in `stm32mp1_boot` (header parse, patch, context,
stub), so a script owns the handoff through the board API. D7(a): build
the ROM stub blob by default when llvm-mc/llvm-objcopy are found
(`build_by_default: have_stm32mp1_rom_stub`). D8(a): generic SoC `i2c`
map for I2C4 with `stpmic1` at 0x33, the model's one IRQ on EVT SPI 95,
and ERR SPI 96 left unwired as debt qemu:U465. D9: pin the debug
catalogue members `fsbl-elf`, `bl32-elf`, `uboot-elf` and `bl2-dts` for
symbolized debugging (D22 review). D10: close or defer qemu:U406 (the
sp_min TZMA1 pages-1 risk: the pinned chain is OP-TEE and has no sp_min,
so it is deferred), downgrade the "handoff must program RCC_BDCR" W5
risk (TF-A programs RCC_BDCR itself; only boots without TF-A need it,
D78), and record the qemu:U458 expectation from the pinned fw-config
(`nsaid_permissions` 0x87FB87FB grants NSAID 0 in non-secure DDR; the
gate stays open until the boot log shows it).
On sign-off: wave qemu:W67 runs the staged work in order. S1 (qemu:U460):
stub blob built by default, DK2 `BOOT_CONTEXT`/`context=`/boot handoff
through the generic `MaskRomTarget` (`rom`, `stm32-v1`), `BOOT_PLACEHOLDERS`
text and a target boot script. S2 (qemu:U461): I2C4/STPMIC1 wiring in the
SoC/board (one IRQ on EVT SPI 95; ERR debt qemu:U465). S3: BL2 through SD
(GPT, FWU metadata, FIP), DDR init, TZC setup. S4: OP-TEE (pager in
SYSRAM, pageable in secure DDR, ETZPC/TZMA1, GIC, CPU1 wake, SCMI
services) and the D5(a) reset-reloaded loading revisit. S5: U-Boot,
including the qemu:U458 gate (SDMMC1 IDMA through the TZC as non-secure
NSAID 0); qemu:U456 only if the gate fails. S6: Linux to login on UART4
(D83 USART FIFO, PB7 card detect). qemu:U462 records this decision and
the stage-0 facts in `.agents/knowledge/patterns/stm32mp1-bringup.md`;
qemu:U463 pins the debug catalogue members; qemu:U464 is the
signature-verify debt; qemu:U406 is deferred; qemu:U458 stays an open
exit gate.

## D88 — U375 W5 TIM15 clock model and guest reset decision
Store: qemu:D88
Signed: 2026-12-30, user
Resolution: TIM15 calibration: option A — model the RCC tim15 kernel
clock output (PLL3/APB2DIV/TIMG2PRER path, following the rtc_ck clock
precedent) plus a TIM15 timer peripheral with TI1 input capture (CCR1
sampled from the configured timer clock and the modelled HSI/CSI
oscillators; TISEL HSI 7 / CSI 8 confirmed against RM0436/SVD),
truthful and reusable for Linux timers. Guest system reset: option A —
implement a generic pyqemu guest reset-request path (PeripheralHandle
reset request through a C helper calling
qemu_system_reset_request(SHUTDOWN_CAUSE_GUEST_RESET), or wiring the
existing C gpio-pwr device) so a guest RCC_MP_GRSTCSETR write resets
the machine; generic, not RCC-specific, tested that a guest RCC write
resets the machine. Rationale: after the U472 TZC-400 narrow-read fix,
OP-TEE no longer aborts at `0x33806ff0` and stops in clock calibration
polling TIM15 (`0x44006000`) `SR.CC1IF` for 500 ms, which the SVD
register stub leaves 0 (panic at `clk-stm32mp1-cal.c:144`); the RCC
system-reset write (`RCC_MP_GRSTCSETR` +0x404) is stored without
acting on it, so the forced-reset loop cannot reset the machine.  A
truthful TIM15 timer driven by a modelled RCC kernel clock is reusable
for Linux timers, and a generic guest reset request keeps the mechanism
outside the STM32 RCC model.
On sign-off: qemu:U472 continues S4 (the TZC-400 narrow-read fix is
already staged) with the TIM15 clock + input-capture peripheral and the
generic guest reset request + RCC wiring; qemu:U473 records this
decision and the U472 S4 diagnosis in
`.agents/knowledge/patterns/stm32mp1-bringup.md` (sections 4.5, 8, 9).

## D89 — U375 W5: DK2 USER button, reset-reloaded firmware and TISEL selection
Store: qemu:D89
Signed: 2026-12-30, user
Resolution: Button option A — add generic board GPIO input/button
support and model the DK2 USER/STM32Programmer button on GPIOA pin 14
(pinned U-Boot DTS `button-user { gpios = <GPIOA 14 0x11>; }`,
active-low pull-up) as released high by default, with a way to assert
it; U-Boot then skips download mode and autoboots.  Firmware reload
option A — reset-reloaded firmware through `Machine.load_data` ROM
blobs (`pyqemu_board_load_data`) for the ROM stub, FSBL image and
BootAPIContext, reloaded at every reset (revisits D87 D5(b)); the boot
test must detect and prove the guest reset.  TISEL 7/8 accepted from
the pinned OP-TEE DT/PRESCAL evidence (HSI 7 -> `hsi_ck`/1024,
CSI 8 -> `csi_ck`/128), with the caveat that RM0436 was not checked
for these encodings.
On sign-off: qemu:U472 continues S4/S5 (worktree `qemu-wt-u472`,
staged, blocked on D90 B1 for the next fresh session); qemu:U474 and
qemu:U480 are the documentation passes over the U472 work.

## D90 — ETZPC DECPROT index 6 is reserved: remove the false GPIOZ gate (B1)
Store: qemu:D90
Signed: 2026-12-30, user (scheduled for the next fresh session)
Resolution: GPIOZ secure-map correction, option B1.  RM0436 Table 94
(§15.6) says ETZPC DECPROT index 6 is **reserved** (not GPIOZ); Table
87 lists GPIOZ as TrustZone-aware with pin-level security
(`GPIOZ_SECCFGR` at `0x54004030`).  The machine's `gpioz-gate` came
from the OP-TEE header's `STM32MP1_ETZPC_GPIOZ_ID=6` and contradicts the
manual; the pinned OP-TEE `st,decprot` omits id 6, so the non-secure
Linux GPIOZ read hits the bogus gate and gets an external abort.  B1
work order for the next fresh session: remove the false GPIOZ ETZPC
DECPROT 6 / `gpioz-gate` (81 -> 80 gates; `RESET_SECURE` without index
6), model GPIOZ as C `stm32mp1-gpio` with `SECCFGR` (0x30) per-pin
security per RM0436 section 13, update `stm32mp15_etzpc.py`/machine
`GATED`, tests, and the G11/U380/U383 signed-map docs and bring-up
notes; then continue U472 to Linux.  Examples: a failed ETZPC access is
normally a bus error while a GPIOZ security denial fails silently; ST
U-Boot `security_init` writes `ETZPC_DECPROT0 = GENMASK(25,0)` then
`GPIOZ_SECCFGR = 0` and enables `RCC_MP_AHB5ENSETR` bit 0.  Alternatives
rejected: B2 quick unblock (defer `SECCFGR`); C open DECPROT 6 (index 6
is reserved in RM0436).
On sign-off: the next fresh session implements B1 in `qemu:U472`'s
worktree, updates the docs it names, and then continues `qemu:U472` to
Linux; `qemu:U480` records D89/D90 and the S4 GPIOZ diagnosis in
`.agents/knowledge/patterns/stm32mp1-bringup.md`.

## D91 — pyqemu gdb endpoints: option surface, defaults and work order (U410 GD1-GD8)
Store: qemu:D91
Signed: 2026-12-31, user
Resolution: The user chose GD1-GD8 as proposed:
- GD1: `gdb=` on `Machine.local`/`Machine.spawn`, honoring the D82
  launcher flags as the default transport, off by default; runtime
  `start_gdb()` later allowed.
- GD2: accepted as proposed: `True` (loopback, port 0), narrow string
  grammar `'tcp:HOST:PORT'`, `'unix:PATH'`, `'chardev:NAME'`, or
  `GdbEndpoint`; refuse `stdio` and raw QEMU `-gdb` pass-through.
- GD3: `wait=True` stop-at-start on the endpoint.
- GD4: `Machine.gdb`/`SpawnedMachine.gdb` returning `ChardevInfo` plus
  the child ready report.
- GD5: off by default, loopback only, explicit `allow_remote`, refuse
  `tcp::PORT`, unix socket in a 0700 directory.
- GD6: single-instance CPU clusters planned from the beginning:
  `Machine.add_cluster()`/`cluster=` on `add_cpu`, `cpu-cluster`
  children before realize, TCG TB grouping, heterogeneous CPUs and
  multiple gdb inferiors on one endpoint.
- GD7: no cross-instance stop coordination now.
- GD8: automated tests use a stub virtual-address breakpoint plus a
  static marker test program; in-guest gdbserver optional.
On sign-off: qemu:U490; the design note is
`.agents/knowledge/patterns/pyqemu-gdb.md`.
Follow-up (2026-12-31, user): approved the U490 public names
(`--gdb tcp|unix`, `--gdb-wait`, `PYQEMU_GDB`/`PYQEMU_GDB_WAIT`,
`GdbEndpoint(chardev=)`/`allow_remote=`, `Cluster`, `Cluster.realize()`,
`MAX_CLUSTERS`, `Machine.clusters`, `CPU.cluster_index`, `gdb_endpoint`,
`gdb_default`/`GDB_ENV`, new `__all__` exports), the post-construction
`gdbserver_start()` mechanism instead of QEMU `-gdb`, and the
`add_chardev` GD5 refusal for a chardev named as a gdb endpoint.
Follow-up (2027-01-01, user, qemu:U498): approved
`SpawnedMachine.start_gdb(endpoint=None) -> GdbEndpoint` (gdb= grammar;
None is TCP 127.0.0.1 port 0, not the launcher default; HMP `gdbserver`
over QMP; success confirmed from the HMP reply and `query-chardev`;
returns the resolved endpoint, `.gdb`/`.gdb_endpoint` populated after;
refusals: `wait=True`, non-loopback without `allow_remote`, unix outside
a 0700 directory, `stdio`/raw `-gdb` strings, missing or non-socket or
attached-frontend chardev -> `ValueError`; `False` and other types ->
`TypeError`; launched with `gdb=`, a second call, closed or CPU-less
machine -> `MachineError`; `unix=True` directory removed on close/reap;
`Machine.local` not extended). Chose the U498 item (6) behaviour: the
launcher `--gdb` default stays strict for a CPU-less machine (clear
`ValueError` naming `gdb=False`) and a CPU-less helper passes `gdb=False`
explicitly, no auto-skip (the U328 uplink child is raw `qemu-system`
argv, unaffected). Chose to drop the proposed `gdbstub/system.c` guard
(`gdbserver_start()` propagating `qemu_chr_fe_init()`'s error instead of
`&error_abort`) from U498: the refusal is Python-side only and the direct
HMP `gdbserver chardev:NAME` abort is recorded as debt qemu:U505.

## D92 — STM32MP157C-DK2 Ethernet model and host bridge (U489 Q1-Q12)
Store: qemu:D92
Signed: 2026-12-31, user
Resolution: "take as recommended":
- Q1 M1: new `hw/net/dwc_eqos.c` Synopsys DWC Ethernet QoS core +
  STM32MP1 subtype `stm32mp1-eth`.
- Q2: Renode EQoS (MIT) behaviour-only reference, no copy.
- Q3: S1 first (channel-0 TX/RX rings, normal descriptors, SWR, RX
  watchdog RIWT, MAC filter, interrupts, back-pressure, migration;
  PTP/EEE/PMT/TSO/COE RAZ/WI), S2/S3 later.
- Q4: HWF0 advertises TXCOESEL=RXCOESEL=TSSEL=0 (no TX/RX checksum
  offload, no TSO/USO and no PTP; Linux does them in software) until the
  silicon HWF0 is known.
- Q5: P1a embedded RTL8211F PHY.
- Q6: MAC from BSEC OTP 57-58 plus matching NIC `mac`.
- Q7: N3 generic pyqemu netdev API with approved spelling:
  `Machine.add_netdev(name, kind, **opts)`, IR `NetdevSpec`,
  `build(eth=...)`; `x-pyqemu-link` (E3) as one kind.
- Q8: socketpair mock in CI; manual/privileged T1 tap; T2 vSwitch+U328
  after U328.
- Q9: guest static IP by `ip addr` script.
- Q10: measure network-stage time base (likely `sleep=on` or no icount).
- Q11: fixed ETH clock first.
- Q12: include the earlier U-Boot `dwc_eth_qos` ping milestone.
On sign-off: qemu:U491 (A1 C model), qemu:U492 (A2 pyqemu wiring/N3
API), qemu:U493 (A3 Linux/U-Boot tests), qemu:U494 (B T2 vSwitch via
E3/EthSegment/U328); the design note is
`.agents/knowledge/patterns/stm32mp1-ethernet.md`.
Follow-up (2026-12-31, user): approved the U492 public names beyond Q7's
`Machine.add_netdev`/`NetdevSpec`/`build(eth=...)`: `Netdev`,
`Machine`/`Construction`/`MachineIR.netdevs`, `NETDEV_KINDS`/`OPTIONS`/
`REQUIRED`/`SLIRP`, `netdev_problem`, `netdev_json`, the overrides
`netdevs` section, `soc_ir(eth_mac=, eth_netdev=)`, `eth_node`,
`mac_otp`, the `ETH_*` constants, DK2 `ETH_MAC='52:54:00:d2:00:01'`,
`ETH_NETDEV='eth0'`, `ETH_FD_OPTIONS`, `eth_netdev()`,
`eth_fd_options()`, `machine_ir(mac=, eth=)`, `construct(eth=...)`, the
`mac`/`slirp` keys of `eth=` and `NetdevSpec.slirp`.  Behaviours
approved: default no-peer NIC warning kept (PHY link up; the link-down
alternative is documented), fixed inferred 266.5 MHz `eth_hclk` with no
RCC gate, and `vmnet-*` left to the U328 uplink.
Evidence/follow-up (2026-12-31, user): RM0436 rev 5 p.3559 gives the
silicon reset values MACHWF0R 0x0a0d73f5 (TXCOE, RXCOE, TSSEL, MMC,
EEE, PMT, VLAN hash, ARP offload, ADDMACADRSEL = 3; GMIISEL bit 1
reads 0 although the DK2 links at 1 Gb/s, likely a reset/doc
artefact) and MACHWF3R 0x20 (DVLAN).  The source PDF was a third-party
mirror (`/tmp/opencode/u491/rm0436.pdf`), not pinned in the catalogue.
User decision: record the evidence now in
`.agents/knowledge/patterns/stm32mp1-ethernet.md` section 7 (from the
U491 review, `qemu:U496`) and defer the S2 offloads until a hardware
dump or a pinned manual confirms HWF0/HWF3.  The Q4 model values (HWF0
0x000c0027, HWF3 0) are unchanged; the implementation is
`hw/net/stm32mp1_eth.c:35,39` at `e47d41e3eb`.

## D93 — U328 vSwitch host-network uplink adapter shape and public names
Store: qemu:D93
Signed: 2026-12-31, user
Resolution: The user accepted the D47 item 4 adapter shape: a guest-less
QEMU child owning the host backend (tap/bridge on Linux, vmnet-* on
macOS, user only with `slirp=True`; switch and adapter unprivileged;
host exposure exactly the backend's, docs/system/security.rst framing).
Accepted new public names: `EthSegment.attach_uplink(netdev, **options)`;
`pyqemu.link.uplink` (`EthUplink` and options, `check_netdev`,
`split_options`, `netdev_type`, `HOST_BACKENDS`); `EthSegment.status()`
`repeatable` key; uplink port entries and host MACs report `peer`/`port`
as `None`.  Kept out of `pyqemu.link.__all__` for now; a D50-style
export may follow.  Security framing per `docs/system/security.rst`.

## D94 — NIC link state when its netdev backend starts link-down
Store: qemu:D94
Signed: 2026-12-31, user
Options: (a) the NIC mirrors its peer's link_down at realize (dwc_eqos,
one line, NIC-specific); (b) a net-core rule that a NIC peered with a
link-down backend starts down (all NICs, upstream semantics); (c) leave
it (documented).
Resolution: Option (b), a net-core rule that a NIC peered with a
link-down backend starts down (all NICs; upstream semantics), not the
NIC-specific option (a) and not option (c).  The NIC follows the
backend's link state on later changes as well (net_client_set_link).
User sign-off 2026-12-31: option (b), a net-core rule that a NIC peered
with a link-down backend starts down (all NICs; upstream semantics).
Implementation: qemu:U500 (wave W74, after U497); check upstream impact
and any existing NIC tests (stream/passt and pyqemu E3-in-child cases);
record the rule and result in
`.agents/knowledge/patterns/stm32mp1-ethernet.md` (section 14).

## D95 — Cortex-M0 instance on a UART link to STM32MP1-DK2 with a Linux verifier (U488 C1-C10)
Store: qemu:D95
Signed: 2027-01-01, user
Resolution: The user chose "take as recommended" for C1-C10:
- C1: M-C, a minimal pyqemu Cortex-M0 SoC/board
  (`pyqemu.machines.cortex_m0_demo`, one file: `armv7m` with
  `cortex-m0-arm-cpu`, `num-irq 32`, `memory` ->system, `cpuclk` from a
  fixed 16 MHz source, flash ROM 256 KiB at 0, SRAM 16 KiB at
  0x20000000, one `nrf51_soc.uart` at 0x40002000 IRQ 2 with a chardev);
  the stock `microbit` board (M-A) stays the firmware cross-check.
- C2: the in-tree nRF51 UART.
- C3: Thumb-1 `.S` firmware `pyqemu/machines/cortex_m0_uart_demo.S`
  assembled by `llvm-mc` + `llvm-objcopy` as the
  `pyqemu-m0-uart-demo` custom target, implementing the note's section
  4 protocol (HELLO/PING/SUM/STAT, RX ring + WFI sleep, RXDRDY
  clear-then-read).
- C4: L-B now, a Python coordinator UART bridge
  (`pyqemu.link.serial.ChardevUartBridge`, provisional, not exported)
  over D6 `PORT_UART`; the L-A test pump stays the debugging fallback;
  L-C (a C chardev `x-pyqemu-link` backend) is a later separate
  decision.
- C5: UART7 (`/dev/ttySTM2`) as a second DK2 UART (`uarts=` board
  option mapping to the SoC's `USART7`, `usart=False`).
- C6: U-a, the typed U-Boot command enables
  `/soc/bus@5c007000/serial@40018000` with `fdt set` (needs C10).
- C7: no-libc static ARM verifier `tests/pyqemu/data/m0uart_check.c`
  built with `clang`/`ld.lld`, delivered as base64 over the UART4
  console.
- C8: T1, T2, T4, T5 in the pyqemu suite; T6 opt-in
  (`PYQEMU_OSTL_TEST=1 PYQEMU_M0UART_TEST=1 --m0uart-stage`) at
  `sleep=on`; T3 and T7 manual.
- C9: the proposed names approved: `pyqemu.machines.cortex_m0_demo`
  (`build`/`construct`), DK2 `uarts=` on `construct`/`build`, `armv7m`
  IR support, `pyqemu.link.serial.ChardevUartBridge` (provisional, not
  exported), `--m0uart-stage`/`PYQEMU_M0UART_TEST`; renames at
  implementation review as for D91's follow-up.
- C10: X-a, `EXTI_HWCFGR3` reset with bit 0 cleared (0x0001FFFE,
  event 32 direct), recorded against qemu:U503; X-b stays U503's
  decision.
On sign-off: design note
`.agents/knowledge/patterns/cortex-m0-uart-link.md`; work order W1-W5
(section 11) as wave qemu:W76: U506 (W1 M0 board), U507 (W2 DK2 UART7 +
fdt + EXTI X-a), U508 (W3 bridge), U509 (W4 verifier + T6), U510 (W5
docs); qemu:U488 stays the umbrella until the T6 `M0UART-PASS`
evidence.

Format for a signed decision:

```
## D<n> — <title>
Store: qemu:D<n>
Signed: <date, by whom>
Resolution: <what was chosen>
On sign-off: <the literal work order, including the design-note/spec edit>
```