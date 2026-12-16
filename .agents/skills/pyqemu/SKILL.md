---
name: pyqemu
description: "Domain knowledge for the QEMU Python/Cython bindings agenda: pxdgen and generated .pxd trees, the pyqemu prototype in qemu-old, machine definitions and Python peripherals, SVD-driven register maps, multi-instance isolation, local/remote interconnect, and performance vs clock-synchronized modes. Load before planning, implementing or reviewing pyqemu work."
---

# pyqemu — Python bindings and simulated environments

## Inherited base instructions

This skill inherits the mandatory protocols in
[`.agents/skill-base.md`](../../skill-base.md):

- **Pre-task knowledge search** — QEMU docs, local design record,
  reference trees, pitfalls
- **Canonical commands** — QEMU build/test gates and harness tools, not
  hand-rolled equivalents
- **Mandatory review** — dual AI review before a code commit; the heavy
  panel when the heavy implementer wrote it
- **QEMU policy** — `AGENTS.md` and `docs/devel/llm-usage.rst`
- **Post-task knowledge evolution** — capture patterns, workflows,
  pitfalls and measured facts

## What this agenda is

- Python/Cython bindings over QEMU's internal libraries, generated with a
  Clang-based `.pxd` generator and then wrapped in hand-written
  high-level classes.
- Machine definitions written in Python: CPUs, memory, buses, devices,
  with automatic register population from SVD files and explicit
  implementation/overrides in Python.
- New peripherals implemented in Python, hosted inside QEMU's
  MemoryRegion/qdev lifecycle.
- Several machine instances in one Python process where QEMU's global
  state permits it; otherwise separate Python subprocesses with an IPC
  link.
- Local and remote connections between instances, and bridges to other
  emulators or Verilog simulators.
- Later, a synchronization epic: performance mode (unthrottled) and
  clock-synchronized mode (quantized cycles, wait for peers), with RTC
  semantics decided explicitly.

The reference ideas come from Simics and Renode. They are behavioural
references, not source to copy. Renode is under a permissive licence but
its code must not be lifted into QEMU without checking compatibility;
Simics is proprietary. QEMU is GPL-2.0-or-later and
`docs/devel/llm-usage.rst` forbids clean-room reimplementation of
incompatible code.

## Current state — important

- This checkout (`/media/2TB/mouse/qemu/qemu`, branch `pyqemu`) tracks
  upstream QEMU at `origin/master`. None of the pyqemu prototype is
  landed here yet.
- The prototype lives outside this checkout at
  `/media/2TB/mouse/qemu/qemu-old/python/pyqemu`.
  - `README.md` records the pxdgen invocation and the generated-header
    commands.
  - `qemu.pyx` is an attempt at a high-level class over low-level QEMU
    functions; `test.py` is the current smoke test.
  - `qemu/`, `qemu-prev/`, `ffi/`, `ffi-prev/` are generated `.pxd`
    trees, partly hand-fixed. They are not checked in. Do not treat any
    one of them as canonical.
  - `meson.build` shows how the prototype is wired into the QEMU build;
    the build-system changes are part of what must be re-derived.
- The modified generator is `/media/2TB/mouse/qemu/pxdgen` (Clang/LLVM
  based, heavily modified). It needs its own refactor/bug-fix epic
  before it can be trusted as the production path.
- `/media/2TB/mouse/qemu/renode` is the machine-definition and
  peripheral-modelling reference (SVD use, Python peripheral model).
- `/media/2TB/mouse/qemu/espressif-qemu` is the Espressif QEMU fork
  (GPL-2.0, ESP32 SoC models on QEMU 9.2.2; no Wi-Fi/BT device).
- `/media/2TB/mouse/qemu/qemu-esp` is the docs/tools mirror of esp-emu,
  a separate closed-source emulator; it is the reference for the
  Wi-Fi/BT/Thread *behaviour*, not for QEMU code.

## The hard problems

### 1. QEMU is not a library by default

The system emulator owns global state: the QOM type table, module init
lists, the main loop, machine selection, option parsing, and subsystem
caches. A second machine in the same process can corrupt the first.
Before promising multi-instance support, identify every mutable global
on the path from `qemu_init` to device realize. Options:

- factor the state into an instance object (large, upstream-sensitive),
- run one machine per subprocess and connect via a stable IPC/link
  protocol (smaller, costs a process boundary),
- hybrid: share target-independent libraries, isolate target/machine
  state.

Present the options to the user; do not silently choose.

### 2. Generated bindings must be reproducible

The `.pxd` tree is an output. The production build must regenerate it
from pinned headers and flags, and a manual fix must either be encoded
in the generator or recorded as a separate, reviewed deviation. Never
hand-edit a generated tree and call it source.

pxdgen's own state is a known risk: it parses Clang AST output and has
local modifications. A separate epic is expected for refactoring and
bug-fixing it. Until that epic lands, treat pxdgen output as a
prototype, not a stable ABI.

### 3. Ownership and the GIL

Every binding must state who owns a pointer, how long it is valid, and
whether Python holds a borrowed or an owned reference. A borrowed
pointer into QEMU-owned memory must not outlive its QOM owner. Python
exceptions must never unwind through C; catch at the callback boundary.
Release the GIL around long C work only when the C path cannot call back
into Python.

### 4. Machine definitions and SVD

A machine definition needs more than register offsets: interrupts,
clocks, buses, memory maps, reset values, peripheral instancing and
overrides for behaviour SVD cannot express. SVD gives the register
layout; Python supplies the wiring and the parts SVD omits. Renode is
the workflow reference. The design must say:

- which SVD dialect(s) are accepted and how conflicts are reported,
- how a Python override replaces or extends a generated register,
- where the machine definition lives and how it is versioned,
- how an unknown peripheral or register access is surfaced (error,
  log, stub),
- whether the machine description is also usable headless and in tests.

### 5. Python peripherals

A Python peripheral is a real qdev device with a MemoryRegion. It must
implement realize, reset, read/write and unrealize, and it must survive
teardown and a second instance. Decide early whether Python callbacks
run on the main loop or an iothread, and how errors are reported without
throwing across C.

### 6. Interconnect and remote instances

Local instances need a link abstraction that does not depend on a
specific transport. Remote instances need serialization, authentication,
latency handling and a clear failure model. Reuse QEMU APIs where they
fit (chardev, socket, QMP, migration streams); extend only with a named
decision. A bridge to another emulator or a Verilog simulator is a
protocol endpoint, not a special case in the machine model.

### 7. Synchronization (later epic)

At least two modes:

- **performance** — each instance runs at its own pace, no global
  barrier; use the emulator's own throttling.
- **clock-synchronized** — run a configured number of cycles or a
  quantized interval, then wait for peers. Quantization is
  configurable (accuracy vs overhead).

Also consider clock accuracy relative to CPU frequency (a 100 MHz core
must not outrun an 800 MHz core), and RTC semantics: host-clock-following
versus emulated-timeline-following are different products. Do not
implement synchronization before the base machine and remote setup is
settled; the user has called it a separate epic.

## Working rules for this domain

- Do not land prototype code as if it were production. Name the
  reference tree and the generated/manual split.
- Do not add a new mutable global. If a QEMU global blocks the design,
  write down the exact symbol and the isolation options.
- Do not claim a `.pxd` is correct; build it, and test the call.
- Do not copy Renode/Simics/espressif-qemu/esp-emu code without a licence
  check and a user decision.
- Do not settle a synchronization or RTC design in a code patch. It is
  a user decision with a written tradeoff.
- A high-level wrapper must not hide an ownership or lifetime rule that
  the low-level API requires.

## Evidence to collect before planning

- The exact pxdgen command and the QEMU configure flags used for each
  generated tree.
- The set of QEMU globals touched by `qemu_init` and the machine path.
- The build-system changes in qemu-old that make the module link.
- The passing prototype tests, and the failures recorded in the
  crash logs under `python/pyqemu/cysignals_crash_logs/`.
- The QEMU libraries that are target-independent and could be shared
  between modules, versus target-specific ones.

## Where things live

| Need | Path |
|---|---|
| Prototype notes and pxdgen commands | `/media/2TB/mouse/qemu/qemu-old/python/pyqemu/README.md` |
| Prototype high-level wrapper | `/media/2TB/mouse/qemu/qemu-old/python/pyqemu/qemu.pyx` |
| Prototype smoke test | `/media/2TB/mouse/qemu/qemu-old/python/pyqemu/test.py` |
| Modified pxdgen | `/media/2TB/mouse/qemu/pxdgen` |
| Renode reference | `/media/2TB/mouse/qemu/renode` |
| Espressif QEMU fork | `/media/2TB/mouse/qemu/espressif-qemu` |
| esp-emu docs (Wi-Fi/BT behaviour) | `/media/2TB/mouse/qemu/qemu-esp` |
| QEMU QOM/qdev docs | `docs/devel/qom.rst`, `docs/devel/qdev-api.rst` |
| QEMU memory API | `docs/devel/memory.rst` |
| QEMU RCU/atomics | `docs/devel/rcu.rst`, `docs/devel/atomics.rst` |
| QEMU iothreads | `docs/devel/multiple-iothreads.rst` |
| Local decisions | `.agents/decisions.md` |
| Epic handover | the store — `handover_show` (frozen history: `.agents/handover/E<n>.md`) |