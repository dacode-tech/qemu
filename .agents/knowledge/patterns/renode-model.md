# Renode machine, SVD and peripheral model

Store node: `qemu:U3`. This note informs `qemu:D3`, `qemu:D4` and `qemu:D9`. It is read-only analysis. Nothing was built and no tests were run.

Path abbreviations used below:
- `$R` = `/media/2TB/mouse/qemu/renode`, at `v1.17.1-118-g9832d72f` (HEAD `9832d72f`)
- `$I` = `$R/src/Infrastructure/src/Emulator`, a submodule at `59288fb28`
- `$P` = `$R/src/Renode/PlatformDescription`

## Overview

Renode describes a machine in two layers:
- **`.repl`** is a declarative platform description. A C# parser-combinator grammar parses it, and a reflection-based "CreationDriver" turns it into objects.
- **`.resc`** is an imperative Monitor script. It handles variables, `include`, macros, and the reset macro.

What it does with SVD may not match what the pyqemu agenda expects:

- **The runtime SVD import does not generate register maps.** `sysbus ApplySVD` parses the `.svd` at load time into a flat `address → register` dictionary. It is used only as a **fallback for accesses that hit no peripheral**: reads return the SVD reset value, writes are logged, and **no state is kept**. Fields, `dim` arrays, enums and interrupts are ignored.
- **Register maps are generated offline, from other sources.** Two generators emit C# partial classes and are checked in:
  - PeakRDL-renode, from SystemRDL. It is Apache-2.0.
  - A SiLabs-internal generator emitting `*.Generated.cs`. The generator itself is not in the tree.
- **Hand-written behaviour goes into a second partial class**, via `partial void` hooks or callback properties on fields.

Python support has three tiers:
1. A whole-peripheral Python model, `Python.PythonPeripheral`, with one script and a `request` object.
2. Per-register hooks on any C# `IProvidesRegisterCollection` peripheral.
3. Per-peripheral bus hooks on the sysbus.

All three run on **IronPython 2.7** (a patched DLL) inside the .NET process. That means no CPython and no GIL. The `ScriptEngine` is static and process-wide; each hook or peripheral gets its own `ScriptScope`.

On multi-instance: many `Machine`s live in one process under the singleton `EmulationManager.Instance`. Each machine owns its own `SystemBus`. The native CPU core (tlib) gets per-instance globals by **copying the `.so` to a temporary file for each CPU and dlopen-ing the copy**.

## Machine definition

### `.repl` grammar
`$P/Syntax/Grammar.cs` (Sprache combinators, MIT):
- **Description** is the usings followed by the entries: `Grammar.cs:462-467`.
- **`using "file"`** is at `:157-166`. A duplicate using is an error (`$P/UsingsGraph.cs:142-145`). Path resolution order is: absolute path, then `./` or `../` relative to the including file, then the Monitor path prefixes (`$P/UserInterface/PlatformDescriptionMachineExtensions.cs:44-71`).
- **Entry** is `[local] name: [Type] [@ register point | @none | @{...}] [as "alias"] { attributes }`: `Grammar.cs:446-455`. Registration forms are at `:246-265`.
- **Attributes** are at `:425-432`:
  - `ctorOrProp: value`. An uppercase first letter means a property; lowercase means a constructor argument (`$P/Syntax/ConstructorOrPropertyAttribute.cs:41`).
  - `preinit[ add]:`, `init[ add]:` and `reset[ add]:` take blocks of Monitor statements (`:293-312`).
  - IRQ wiring is `src -> dest@n`, `[0-3] -> dest@[..]`, `-> none`, plus `dest#localIdx` (`:394-423`).
- **Values** are strings, `'''multiline'''`, numbers (hex or decimal, with `_` separators), ranges `<start, +size>`, enums, references, lists, dicts, inline `new Type {..}` objects, `none` and `empty` (`:168-244`).
- An indentation-based syntax is pre-lexed into braces (`$P/PreLexer.cs:335,381`).

### Inheritance and overrides (merge)
- Every entry with the same name across the using graph is merged, depth-first, in file order (`$P/CreationDriver.cs:237-240`, `$P/Variable.cs:31-39`).
- Merge rules are in `$P/Syntax/Entry.cs:43-108`:
  - The type may only be stated identically.
  - A later registration replaces the earlier one, together with its alias.
  - A later ctor/property attribute replaces the earlier one **with the same name**.
  - IRQ attributes are **unioned**.
  - `preinit`, `init` and `reset` either merge via `add` or replace.
- `x: none` deletes an attribute at merge time (`CreationDriver.cs:1724-1727`).
- A type may be declared only once (`CreationDriver.cs:138-158,217-230`).
- `local` scopes a variable to its file (`$P/VariableStore.cs:20-34`).
- Real use: `platforms/cpus/stm32f429.repl:1` does `using "./stm32f4.repl"`, then reopens `sysbus` to add `init: ApplySVD …` (`:9-11`).

### Loader pipeline
`CreationDriver.ProcessInner` (`$P/CreationDriver.cs:232-369`) runs under the machine's paused state (`:234`):
1. Parse the usings graph.
2. Collect declarations.
3. Merge.
4. Run `preinit`. Types are resolved only after preinit, so preinit can compile C# (`:247-267`).
5. Validate (`:279-284`).
6. Sort for creation and construct via reflection (`:286-301`).
7. Set properties and connect IRQs, inserting IRQ combiners for fan-in (`:303-312`).
8. Register on buses, iterating until no further progress is made (`:314-332`).
9. Run the `init` sections (`:334-346`).
10. Register the `reset` sections (`:348-353`).
11. Call `machine.PostCreationActions()` (`:368`).

Entry points are `machine LoadPlatformDescription @f` and `LoadPlatformDescriptionFromString` (`PlatformDescriptionMachineExtensions.cs:18-26`). Both pull the **process-global Monitor surrogate** (`:30`).

### `.resc`
`.resc` is a Monitor script:
- `$var ?= value` sets a variable only if it is unset (`$I/Extensions/UserInterface/Monitor.cs:599-609`; token at `Tokenizer/Tokenizer.cs:76-77`).
- `include @x` dispatches on the file extension: `.py`, `.cs` (ad-hoc C# compile), `.repl`, or anything else as a script (`Commands/IncludeFileCommand.cs:81-94`).
- `macro reset """…"""` is replayed on machine reset (`Monitor.cs:883-902`).
- Example: `scripts/single-node/stm32f4_discovery.resc:4-30`.

### Minimal complete example
This is illustrative and was composed from the grammar. Not run.
```
// board.repl
using "./soc.repl"                 // soc.repl declares: uart: UART.X @ sysbus 0x4000_1000; nvic: …
mem: Memory.MappedMemory @ sysbus 0x2000_0000
    size: 0x10000
uart:                              // reopen = override/extend
    -> nvic@5
regs: Python.PythonPeripheral @ sysbus 0x4000_2000
    size: 0x100
    initable: true
    script: '''
if request.IsInit:
    r = {}
elif request.IsRead:
    request.Value = r.get(request.Offset, 0)
elif request.IsWrite:
    r[request.Offset] = request.Value
'''
sysbus:
    init:
        ApplySVD @soc.svd
```
```
# run.resc
$name ?= "demo"
mach create $name
machine LoadPlatformDescription @board.repl
macro reset "sysbus LoadELF $bin"
runMacro $reset
```

## SVD

- **Parse.** `$I/Main/Peripherals/Bus/SVDParser.cs` (916 lines, MIT) uses `XDocument.Load` and transparently gunzips (`:23-83`).
  - Representation: private `SVDDevice` → `SVDPeripheral` → `SVDRegister` (`:416-857`).
  - `RegisterSettings` cascades `size`, `resetValue`, `access` and `address` from device to peripheral to cluster to register (`:861-886`, `:451-497`).
  - `derivedFrom` is supported for peripherals, clusters and registers (`:547-581`, `:603-716`).
  - Clusters concatenate offsets.
  - `<field>`, `dim`, `<enumeratedValues>` and `<interrupt>` are **not parsed**. `rg 'dim|<field|interrupt' SVDParser.cs` finds nothing outside `GetMandatoryField`.
  - Registers wider than 64 bits get a reset value of 0, with a warning (`:771-781`).
  - Overlapping registers at one address are merged: the names are joined with `|` and the access flags are OR-ed (`:301-318`, `:786-794`). This is the only "conflict report".
  - The device endianness is honoured for the reset value (`:840-853`).
- **Interpreted at runtime, not generated.** `SystemBus.ApplySVD(path)` appends a parser to `svdDevices` (`$I/Main/Peripherals/Bus/SystemBus.cs:609-613`). It is reachable from `.repl` `init:` blocks on `sysbus`, as in `stm32f429.repl:11`.
- **Where SVD sits in the access path.** In the read path (`SystemBusGenerated.cs:30-75`), checks run in this order:
  1. Access permissions.
  2. Locked range.
  3. A tag with `OverridePeripheralAccesses`.
  4. A registered peripheral, under its per-peripheral lock (`:59-75`).
  5. Otherwise `ReportNonExistingRead` (`SystemBus.cs:2527-2574`): throw if `UnhandledAccessBehaviour` says so; return the tag default if tagged; otherwise try **each SVD in `ApplySVD` order** (`:2564-2570`); otherwise log a warning and return 0.

  Writes follow the same pattern (`:2576-2612`).
- **What SVD dispatch does.** On a read it returns `ResetValue`, assembling a value across registers on unaligned or multi-register accesses. On a write it only logs success, or failure for a read-only register (`SVDParser.cs:85-132`, `:239-299`). Write-once is logged as such, but **no value is stored**.
- **SVD files are not in the tree.** They are downloaded from `dl.antmicro.com` at runtime. There are about 17 `ApplySVD @https://…` uses under `platforms/` (rg output in Commands run).
- **Offline register-map generation (the real codegen):**
  - PeakRDL-renode: SystemRDL → C# `partial class` (`$R/tools/PeakRDL-renode/README.md:27-60`). Example output: `$I/Peripherals/Peripherals/I3C/Chipsalliance_I3C_generated.cs:1` ("Generated by PeakRDL-renode").
  - PeakRDL-repl: SystemRDL → `.repl` (`$R/tools/PeakRDL-repl/README.md`).
  - The SiLabs generator emits `*.Generated.cs` marked "Auto-Generated Peripheral - DO NOT EDIT" (`$I/Peripherals/Peripherals/Timers/SiLabs_TIMER_1.Generated.cs:9-11`). There are 33 such files in `Miscellaneous/SiLabs` alone. The generator is not in the tree.
  - `tools/dts2repl` converts device tree to `.repl`. It is a submodule, Apache-2.0.

## Overrides and hooks

Extension points, from the most structural to the most ad hoc:

1. **Generated partial class plus a hand-written partial.**
   - SiLabs pattern: every field calls `partial void X_ValueProvider/X_Write/X_Read`, and every register calls `X_Read/X_Write` (`SiLabs_TIMER_1.Generated.cs:309-335`, declarations `:2197-2199`). The reset path calls `partial void TIMER_Reset()` (`:104-107`).
   - The hand file implements only what it needs (`Timers/SiLabs_TIMER_1.cs:35-158`). An unimplemented partial method compiles away, so the default behaviour is the generated field storage.
   - PeakRDL pattern: `partial void Init()` runs after the generated constructor, and callbacks are attached afterwards as properties (`README.md:62-160`). The properties are `Read/Write/Change/ValueProviderCallback { get; set; }` (`$I/Main/Core/Structure/Registers/RegisterField.cs:36-44`).
   - Precedence is fixed by C# semantics: one generated definition per register, and behaviour layered through the hooks.
2. **Per-register Python hooks** on any `IProvidesRegisterCollection<…>` peripheral (`$I/Extensions/Hooks/RegisterCollectionHookExtensions.cs:16-260`; engine `RegisterCollectionHookPythonEngine.cs:23-51`). The dispatch is in `BaseRegisterCollection.TryRead/TryWrite` (`$I/Main/Core/Structure/Registers/RegisterCollection.cs:192-262`):
   - before-read: a non-null `value` **bypasses** the register (`:194-202`).
   - after-read: a non-null value replaces the result (`:210-217`).
   - before-write: a non-null value replaces the written value (`:246-250`).
   - after-write: observe only (`:254-257`).
   - **At most one hook per kind per offset.** Adding a second throws (`:316-375`).
   - **Asymmetry:** read hooks fire even when no register is defined at that offset, so they can synthesise one. Write hooks fire only when a register exists (`:244`).
   - In-tree use: `platforms/cpus/stm32c5a3.repl:161-164` aliases offset 0x18 to 0x8 from an `init:` block.
3. **Bus-level peripheral hooks.** `sysbus SetHookAfterPeripheralRead` and `SetHookBeforePeripheralWrite` take a Python string and an optional subrange (`$I/Extensions/Hooks/SystemBusHooksExtensions.cs:16-32`; engine `BusPeripheralsHooksPythonEngine.cs:21-80`). The script may rewrite `value`.
4. **Sysbus tags** (`Tag`) stub address ranges: a default value, silent, pausing, throw, or `OverridePeripheralAccesses` (`SystemBus.cs:590-606`, `SystemBusGenerated.cs:47-57`).
5. **Ad-hoc C#.** `include @file.cs` compiles at runtime (`IncludeFileCommand.cs:85-87`). A `.repl` `preinit:` can do this before type resolution (`CreationDriver.cs:263-267`).

Error surfacing:
- Hook runtime errors are **logged, not thrown** (`RegisterCollectionHookPythonEngine.cs:33-36`, `BusPeripheralsHooksPythonEngine.cs:35-38`).
- An unhandled register is logged through `LogUnhandledRead/Write` (`RegisterCollection.cs:182,232`).

## Python peripheral API

Source: `$I/Main/Peripherals/Python/PythonPeripheral.cs` and `PeripheralPythonEngine.cs`.

- **Construction.** The parameters are `size`, `initable`, and exactly one of `script` or `filename`; anything else is a `ConstructionException` (`PythonPeripheral.cs:43-81`). The script is compiled at construction, and a syntax error becomes a `ConstructionException` (`:58-63`, `PeripheralPythonEngine.cs:100-110`, `Core/PythonEngine.cs:51-59`).
- **Registration.** `.repl` `Python.PythonPeripheral @ sysbus addr`, or `machine PyDevFromString/PyDevFromFile script addr size initable [name]` (`PythonPeripheral.cs:20-38`).
- **Execution model: the whole script runs on every event.** There are no callback functions. The script branches on `request.IsInit/IsRead/IsWrite/IsUser` (`PeripheralPythonEngine.cs:128-180`).
  - `request` carries `Value`, `Length` (1/2/4/8), `Type`, `Offset`, `Absolute` (from `IAbsoluteAddressAware`, `PythonPeripheral.cs:91-94`) and a monotonic `Counter`.
  - Persistent state is simply variables in the per-instance `ScriptScope`.
  - Injected names are `request`, `self` (the C# peripheral), `size`, `logger`, `LogLevel` (`PeripheralPythonEngine.cs:21-25,104-106`), plus the base set: `emulationManager`, `pythonEngine`, `monitor`, `clr` imports of the Renode assemblies (`Core/PythonEngine.cs:143-158,201-221`).
- **Widths.** Byte, word, dword and qword all route to `HandleRead/HandleWrite`, then the result is truncated (`PythonPeripheral.cs:96-142`, `:196-217`).
- **User channel.** `ControlRead/ControlWrite(command, value)` gives Monitor-driven `USER` requests (`:149-166`).
- **Worked example.** `platforms/cpus/stm32g0.repl:202-` models an RCC: it builds a `data` dict on init and decodes bits on write. A minimal counter is in `scripts/complex/external_control/renode_externally_controlled_peripherals.resc:8-19`.
- **Language.** IronPython 2.7: `Infrastructure.csproj:24-34` (`IronPython.StdLib 2.7.12.0`, patched DLL). Python 2 syntax is in use, e.g. `print rand.getrandbits(32)` at `stm32f4_discovery.resc:20`.

## Lifecycle

| Phase | Renode behaviour | Evidence |
|---|---|---|
| create | constructor compiles the script; no Python runs yet | `PythonPeripheral.cs:43-81` |
| init | lazy: the first access, or `Reset`, runs `INIT` once if `initable` | `:83-90,187-194` |
| read/write | `EnsureInit`, set `request`, execute the whole script | `:196-222` |
| reset | `inited=false; EnsureInit()` re-runs INIT (scope variables survive unless INIT overwrites them) | `:168-172`; called from `Machine.Reset` `Core/Machine.cs:829-845` |
| teardown | **none**: not `IDisposable`, so it is skipped by `Machine.Dispose` | `Core/Machine.cs:112-122` |
| snapshot | scope variables are serialised (reserved and module names excluded); code is recompiled on load | `Core/PythonEngine.cs:162-197`, `PeripheralPythonEngine.cs:67-98`; test `Main/Tests/UnitTests/PythonPeripherals/SerializationTests.cs` |

Exceptions:
- `PythonEngine.Execute` converts only `UnboundNameException`, `MissingMemberException` and `ArithmeticException` into a `RecoverableException`. **Everything else is rethrown** into the bus access (`Core/PythonEngine.cs:61-84`).
- On a CPU path this aborts and halts the CPU (`tests/unit-tests/python-engine.robot:58-70`).
- C# to native unwinding needs `INativeUnwindable`; otherwise the process exits (`Main/Utilities/Binding/INativeUnwindable.cs:10-16`).

Threading:
- Bus accesses run on the accessing CPU's thread, serialised by a **per-peripheral lock** (`SystemBus.cs:1272-1277`, `SystemBusGenerated.cs:68-75`).
- `ControlRead` from the Monitor does not take that lock. This is read from the code only; any race was not verified.
- IronPython has no GIL. The `ScriptEngine` is one static instance (`Core/PythonEngine.cs:30,110`); scopes are per instance.

## Tests and examples

None of these were run: there is no `dotnet`/`mono`/`renode` on the host, no `output/`, and no `lib/resources` (the prebuilt IronPython DLL is missing).

| What | File | Run (from `$R`, after a build) |
|---|---|---|
| SVD parser (32 NUnit cases: mandatory fields, endianness, access, unaligned, derivedFrom, inheritance) | `$I/Main/Tests/UnitTests/SVDParserTests.cs:32-982` | `./renode-test src/Infrastructure/src/Emulator/Main/Tests/UnitTests/UnitTests.csproj -f SVDParserTests` (`tests/tests.yaml:2`; `-f` at `tests/tests_engine.py:120`) |
| PythonPeripheral syntax errors | `tests/peripherals/PythonPeripheral.robot:14-29` | `./renode-test tests/peripherals/PythonPeripheral.robot` |
| PyDev qword, Python engine errors | `tests/unit-tests/python-engine.robot:26-96` | `./renode-test tests/unit-tests/python-engine.robot` |
| Bus peripheral hooks | `tests/unit-tests/peripheral-hooks.robot:10-43` | `./renode-test tests/unit-tests/peripheral-hooks.robot` |
| Python peripheral snapshot | `UnitTests/PythonPeripherals/SerializationTests.cs` | via `UnitTests.csproj` |
| PeakRDL generators | `tools/PeakRDL-renode/tests/`, `tools/PeakRDL-repl/tests/peakrdl-repl.robot` | per the READMEs (needs `pip install peakrdl`) |
| SVD in platforms | `platforms/cpus/stm32f429.repl:9-11`, `tests/unit-tests/zephyr-ram-console.repl:37,43` | demo or robot suites |

Gaps:
- No in-tree robot test exercises `Add*Hook` on register collections; the only use is `stm32c5a3.repl:161-164`.
- No end-to-end test asserts SVD fallback values over a live bus.

## Adopt vs reimplement

These are options for the user to choose between. No design decision has been taken.

**Worth adopting as workflow ideas (behaviour, not code):**
1. Layered machine files with **same-name merge**: a reopened entry overrides attributes, IRQs are unioned, `x: none` deletes. This is a clean SoC → board → test-variant split for D3, whatever the syntax (Python dict/DSL, YAML, or a QOM-property overlay).
2. Separate `preinit` / `init` / `reset` script hooks per node, with `add` for extension.
3. A clear **unhandled-access precedence chain**: model, then tag/stub, then description-derived fallback, then log or throw, under a configurable `UnhandledAccessBehaviour`. QEMU analogues already exist: `hw/misc/unimp.c` (`create_unimplemented_device`, `include/hw/misc/unimp.h`) and `-d unimp`.
4. Register maps generated offline into a **"generated" artifact plus a hand-written partial**, with per-field hooks. QEMU already has `include/hw/core/register.h:34-55` (`pre_write`/`post_write`/`post_read`), so a generator could emit `RegisterAccessInfo` tables (C) or Python classes over them.
5. Register hook semantics: before-read may bypass, after-read may replace, before-write may rewrite, after-write observes, one hook per offset.
6. Snapshot of Python peripheral state by serialising scope variables. This maps onto VMState design for D4.

**Do not adopt (they do not meet the agenda's stated needs):**
- Runtime SVD as a reset-value-only, stateless fallback. The agenda wants register population with state, fields and overrides. Renode itself gets that from offline SystemRDL/SiLabs codegen, not from SVD.
- The script-re-executed-per-access, `request`-object API with no teardown. For D4 a QEMU Python peripheral needs explicit realize/unrealize/reset/read/write callables plus an exception barrier. Renode's partial conversion (3 exception types → error, the rest rethrown) is the behaviour to avoid.
- IronPython 2.7 and in-CLR hosting. They do not transfer to CPython/Cython, and they hide GIL questions.

**Must be reimplemented, not copied:**
- Everything is C# on .NET plus IronPython. No code transfers mechanically to C/Cython. Any port is a rewrite, and `docs/devel/llm-usage.rst` forbids clean-room reimplementation of licence-incompatible code. Renode is MIT (see Licence), so this applies only to the Apache-2.0 pieces.
- The PeakRDL tools are Apache-2.0. If QEMU ever ships or links a generator, that is a separate D9 question.

## User intent for SVD (2026-12-05)

The intended use is **not** Renode's runtime `ApplySVD` fallback. The user wants SVD as a **preprocessing** source for register mappings, default values and POR/reset values, so that registers not covered by the device model warn rather than fault.

QEMU already has the relevant primitives:

- `RegisterAccessInfo` carries `reset`, `ro`, `w1c`, `unimp` and the `pre_write`/`post_write`/`post_read` hooks (`include/hw/core/register.h:34-55`).
- `register_read_memory()`/`register_write_memory()` log an unknown register and return 0 / ignore the write (`hw/core/register.c:179-233`).
- `create_unimplemented_devices()` adds overlapping regions with an explicit priority (`hw/misc/unimp.c:100-117`), the pattern for a lower-priority fallback overlay.

Constraints to settle before implementation:

- `register_write_val()` asserts `reg->data` (`hw/core/register.c:23-25`), so the Register API is stateful; a stateless POR-only fallback needs a custom `MemoryRegionOps` or allocated backing storage.
- A lower-priority overlay only sees addresses the device model does not map. A device that maps the whole peripheral and ignores a register internally never reaches the fallback; it must leave holes or use the generated table itself.
- Stateful fallback registers need reset and migration semantics; the warning level (`LOG_GUEST_ERROR` vs `LOG_UNIMP`) and rate policy are open.
- Build-time generation vs runtime parsing, and SVD file provenance/licence, remain D3/D9 choices.

Renode remains a reference for the precedence chain (`UnhandledAccessBehaviour`) and per-register hooks, not for `ApplySVD`.

## Licence

| Component | Licence | Evidence |
|---|---|---|
| Renode root | MIT, © Antmicro | `$R/LICENSE:1-30` |
| Infrastructure submodule (SVDParser, PythonPeripheral, PythonEngine, hooks, registers, SystemBus) | MIT | `$R/src/Infrastructure/LICENSE:1-12`; per-file headers, e.g. `SVDParser.cs:1-6` ("Copyright (c) 2010-2024 Antmicro … MIT") |
| PythonPeripheral, PythonEngine | MIT, Antmicro plus "Realtime Embedded 2011-2015" | `PythonPeripheral.cs:1-7`, `Core/PythonEngine.cs:1-7` |
| PlatformDescription grammar and driver | MIT | `$P/Syntax/Grammar.cs:1-6` |
| SiLabs generated peripherals | MIT, Antmicro plus Silicon Labs | `SiLabs_TIMER_1.Generated.cs:1-7` |
| PeakRDL-renode, PeakRDL-repl | **Apache-2.0** | `$R/tools/PeakRDL-*/LICENSE:1-3` |
| dts2repl | **Apache-2.0** | `$R/tools/dts2repl/LICENSE:1-3` |
| `SystemBusGenerated.cs` | no header; generated from `.tt` | `SystemBusGenerated.cs:1-5` |

Notes:
- The headers point to `licenses/MIT.txt`, which does not exist in the submodule. The root `LICENSE` is the operative text.
- MIT is GPL-2.0-or-later compatible, but copying still needs the notice kept and a per-file provenance record under QEMU policy (D9).
- Apache-2.0 is generally treated as incompatible with GPLv2-only and compatible with GPLv3. This is a D9 user/legal decision; it was not assessed here.
- Simics is proprietary and out of scope.

## Multi-instance

What Renode does:
- **Process model.** One process holds an `Emulation` holding N `Machine`s (`$I/Main/Core/Emulation.cs:284,723`), under a singleton `EmulationManager.Instance` (`Core/EmulationManager.cs:39-49`). There are 258 `EmulationManager.Instance` references across `$I`.
- **Per-machine state.** Each `Machine` owns its `SystemBus` (`SystemBus.cs:41-45`), its peripheral tree, a local time source, and `svdDevices` (`SystemBus.cs:2373,2645`).
- **Native-core isolation trick.** Each CPU calls `PlatformFileLoader.CopyPlatformFile("translate-<arch>-<endian>.so")`. That copies the library to a fresh temporary file (`Main/Utilities/Paths/PlatformFileLoader.cs:27-36`), which is then dlopen-ed through `NativeBinder` (`Peripherals/Peripherals/CPU/TranslationCPU.cs:1959-1962`, `Main/Utilities/Binding/NativeBinder.cs:60-64`). Every CPU gets private copies of tlib's C globals.
  - This is directly relevant to QEMU's global-state problem as an option to put next to "refactor to instance" and "subprocess per machine". A QEMU variant could copy-and-dlopen or use `dlmopen` on a shared-library build.
  - Risks to evaluate (not tested): TLS, signal handlers, atexit, glib main-context globals, and loader namespace limits.
- **Process-global pieces that would block true isolation:**
  - the static IronPython `ScriptEngine` (`Core/PythonEngine.cs:30`)
  - the Monitor surrogate used by the `.repl` loader (`PlatformDescriptionMachineExtensions.cs:30`)
  - `TemporaryFilesManager.Instance` (`SVDParser.cs:37`, `PlatformFileLoader.cs:30`)
  - `ObjectCreator.Instance`
- **Time sync between machines** goes through the `MasterTimeSource` quantum (`Core/Emulation.cs:203-212`). That belongs to the later synchronization epic.

## Commands run

All are read-only.
- `cd $R && ls; git log --oneline -3; git describe --tags` → `9832d72f`, `v1.17.1-118-g9832d72f`
- `git submodule status | head`; `cat .gitmodules | head -40` → `src/Infrastructure` and the `lib/*` submodules
- `head -30 LICENSE`; `head -12 src/Infrastructure/LICENSE`; `head -3 tools/PeakRDL-*/LICENSE tools/dts2repl/LICENSE` → MIT / Apache-2.0
- `rg -il svd src --type cs`; `rg -l PythonPeripheral src` → the file set above
- `wc -l` on SVDParser, Python, PlatformDescription → `SVDParser.cs` 916, `PythonPeripheral.cs` 232, `CreationDriver.cs` 2090, `Grammar.cs` 519
- `rg -n 'dim|<field|addressBlock|interrupt' SVDParser.cs` → no matches outside field helpers
- `rg -n ApplySVD platforms tests scripts` → about 17 platform uses, all `@https://dl.antmicro.com/...`
- `rg -n 'Add(Before|After)(Read|Write)\w*Hook' tests platforms scripts` → only `platforms/cpus/stm32c5a3.repl:163-164`
- `rg -n -i ironpython src/Infrastructure/src/Infrastructure.csproj` → `IronPython.StdLib 2.7.12.0`, patched DLL path
- `which renode dotnet mono` → not found; `ls output lib/resources` → missing
- `sed`/`rg` reads of every file cited above
- On the QEMU side: `rg pre_write include/hw/core/register.h`; `rg -l create_unimplemented_device include` → `include/hw/misc/unimp.h`

## Blocked

- **No Renode test was run.** The host has no .NET or Mono, the tree is not built (`output/` is missing), and the prebuilt `lib/resources` (IronPython DLL) is absent. Every test result above is `not run`.
- The SVD files used by the platforms are remote and were not fetched (no network use was attempted).
- The SiLabs register generator source is not in the tree, so its SVD-versus-other input could not be confirmed. The ID-version header suggests an internal IP database.
- The Renode user documentation (renode-docs) is a separate repository and was not read.
