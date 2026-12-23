# pyqemu adoption plan and risk register

Store: `qemu:U5` · Epic: E1 · Status: user-reviewed 2026-12-09 ·
Decisions D18-D22 signed.

## Answer first

**Can the four layers work?** Yes, with conditions.

**What QEMU does today.** Upstream QEMU never builds a machine from a
DTB. A C board creates its devices with qdev, then writes a DTB as
output for the guest (`hw/arm/virt.c:404`, `:1512-1560`). `-dtb` is
guest-only plumbing (`hw/arm/boot.c:480-496`).

**What is new work.** "DTS as the low-level machine description" needs
three pieces QEMU does not have:

- a DTS/DTB → QOM alias layer;
- a way to build a machine from Python;
- external port devices for GPIO, analog and buses.

**What already exists.** QEMU has the building blocks:

- reusable SoC containers (`hw/arm/stm32f405_soc.c:61-276`);
- the qdev, sysbus and clock APIs;
- `qdev_intercept_gpio_out`;
- chardev, netdev, usb-redir and CAN backends;
- QMP and `python/qemu/machine`.

**Evidence that aliasing is the cost centre.** Renode's DTS→`.repl`
converter `dts2repl` is 2821 lines of Python, with 580 compatible-string
mappings, 390 board overlays and per-binding special cases
(`tools/dts2repl/dts2repl/dts2repl.py:1495-1560`).

**Signed 2026-12-09 (D18-D22).**

- D18/A2: make a normalized Python machine IR the contract, which keeps
  D3's "declarative schema"; DTS and SVD are importers into it.
- The IR/DTS/SVD layers are construction-time only. They establish the
  low-level QEMU objects; once built, the runtime path is C. Runtime
  Python cost is limited to Python peripherals (E6) and cross-entity
  connector communication.
- D19/P1: the DTS pipeline is `cpp` + `dtc -@` → DTB + a small Python
  FDT reader; dtc is gated or system-provided, not an unconditional
  dependency.
- D20/M1: one generic C machine with one registered construction hook
  turns the IR into a machine; M2 may be revisited later.
- D21/G3: in-process Python peripherals provide the first external
  ports; the G1 GPIO-link device is deferred until cross-process
  GPIO/analog is needed.
- D22/L-b: pin upstream DTS/SVD URLs and keep a local catalog with
  hashes; no vendoring.
- Start the composition layer and the DTS/SVD importers as pure Python,
  in parallel with E2/E3. Use existing QEMU SoC C files as the test
  oracle.

The Renode component/machine/simulation detail is in
[`renode-model.md`](renode-model.md), "Components and simulation setup
(2026-12-09 re-read)".

## What QEMU offers today

### Machines and devices

- **Machine type.** A `MachineClass` with `mc->init` (O
  `hw/core/null-machine.c:45-53`; `hw/arm/netduinoplus2.c:43-68`).
  Board init runs in `qemu_init_board` → `machine_run_board_init` (O
  `system/vl.c:2733-2741`; `hw/core/machine.c:1627`). There is one
  `current_machine` per process (O `include/hw/core/boards.h:27`,
  `hw/core/machine.c:238`).
- **Reusable SoC component.** The STM32F405 SoC is a `SysBusDevice`
  container:
  - children via `object_initialize_child` (O
    `stm32f405_soc.c:61-85`);
  - clocks and links (`:158-160`);
  - MMIO maps (`:172-249`);
  - `create_unimplemented_device` for the gaps (`:257-276`).
  - The board is a thin `MachineClass` around it (O
    `netduinoplus2.c:46-51`). **I:** existing SoCs are the natural
    components for "an existing C machine part inside a Python board".
- **Rust device.** `pl011` is `#[derive(qom::Object, hwcore::Device)]`
  with `#[property]` and `TYPE_NAME = TYPE_PL011` (O
  `rust/hw/char/pl011/src/device.rs:96-177`). Kconfig chooses the C or
  the Rust implementation of the *same* QOM type name (O
  `hw/char/Kconfig:12-18`). There is no Rust machine (O `rg
  MachineClass rust` found nothing). **I:** from a component's point of
  view, C and Rust are identical; the QOM type name is the interface.
- **qdev and sysbus API:**
  - `qdev_new` (O `include/hw/core/qdev.h:419`), `qdev_realize`
    (`:462`);
  - `qdev_get_gpio_in` (`:601`), `qdev_connect_gpio_out[_named]`
    (`:652,680`), `qdev_init_gpio_*` (`:747,776`), `qdev_pass_gpios`
    (`:841`);
  - `sysbus_init_mmio` (O `sysbus.h:71`), `sysbus_connect_irq`
    (`:80`), `sysbus_mmio_map[_overlap]` (`:83-89`);
  - init phases (O `qdev.h:1127-1161`); `-preconfig`/`x-exit-preconfig`
    (O `vl.c:2828`).
- **Limits of CLI and QMP construction:**
  - sysbus devices default to `user_creatable=false` (O
    `hw/core/sysbus.c:310`);
  - only allow-listed "dynamic sysbus" devices exist (O
    `hw/arm/virt.c:4179-4184`; `hw/core/sysbus-fdt.c:175`).
  - **I:** an MCU board cannot be assembled with `-M none -device …`,
    because IRQ/MMIO wiring needs C (or bindings) in board init.
- **Process-global state on the construction path:**
  - `system_memory`, `address_space_memory` (O
    `system/physmem.c:98-102`);
  - `serial_hds` (O `system/vl.c:190-191,1484`);
  - `nd_table` (O `net/net.c:83`, `:1240`);
  - `main_system_bus` (O `hw/core/sysbus.c:313,327`);
  - `qemu_init` reports errors through `error_fatal` (O
    `system/vl.c:2868`, `:3889`).
  - **I:** this supports D1 (subprocess per machine) and pre-validating
    the IR before spawning.

### DTS/DTB

- **Build plumbing.**
  - libfdt comes from the system or the `dtc` subproject, built with
    `tools=false` and `python=disabled` (O `meson.build:2050-2082`).
    This branch adds scoped PIC under `python_bindings` (O `:2075-2077`,
    option at `:78`).
  - The `dtc` wrap is pinned at `b6910be` (2021, version `1.6.0`) (O
    `subprojects/dtc.wrap`, `subprojects/dtc/meson.build:2`).
  - **Licences:** dtc is GPL-2.0-or-later (O `dtc.c:1`); libfdt and
    pylibfdt are GPL-2.0-or-later OR BSD-2-Clause (O `libfdt/fdt.c:1`,
    `pylibfdt/libfdt.i:1`).
  - `pc-bios/dtb/meson.build` runs the external `dtc` when it is found
    and otherwise installs prebuilt DTBs (O). That is a precedent for
    an optional build-time dtc.
  - **Host:** `dtc` and `fdtdump` are not installed. The Python modules
    `libfdt`, `devicetree`, `fdt`, `cmsis_svd` and `svd` are absent
    (O).
- **API** (O `include/system/device_tree.h`):
  - create and load: `create_device_tree` (`:17`), `load_device_tree`
    (`:18`; `system/device_tree.c:77`, header check `:117`);
  - lookup: `qemu_fdt_node_path` (`:46`; `.c:299`),
    `qemu_fdt_node_unit_path` (`:63`);
  - setters: `qemu_fdt_setprop*` (`:65-90`);
  - getters: `qemu_fdt_getprop[_cell]` (`:103,117`);
  - phandles and nodes: `qemu_fdt_get_phandle`, `alloc_phandle`,
    `nop_node`, `add_subnode`, `add_path` (`:120-124`);
  - dump: `qmp_dumpdtb` (`.c:635`).
- **Where `-dtb` goes.**
  - `-dtb` → machine property `dtb` (O `vl.c:3049`;
    `hw/core/machine.c:1109`; `qemu-options.hx:4664`).
  - ARM boot loads the file or calls `get_dtb`, then patches `/memory`,
    `/chosen` and `/psci` (O `hw/arm/boot.c:480-604`).
  - `sysbus-fdt.c` maps QOM type → FDT node writer for dynamic devices
    (O `:53-145`); this is the *inverse* of aliasing.
  - **I, not read:** the out-of-tree Xilinx QEMU fork has a DTB-driven
    generic machine (`fdt_generic`). Upstream has no equivalent (O `rg
    fdt_generic hw include` found nothing).

### What a DTS can and cannot express (I, from the DT spec and the files above)

| | Contents |
|---|---|
| **Can** | CPUs (compatible, `reg`, `clock-frequency`); memory and SRAM; peripheral instances (`compatible`, `reg`, `status`); interrupt topology (`interrupt-parent`, `interrupts[-extended]`; cell meaning depends on the controller binding); clocks (`clocks`, `clock-names`, assigned rates); GPIO consumers (`*-gpios`); bus children (I²C address, SPI chip select, USB ports); pinctrl; DMA channels; board parts (`gpio-leds`, `gpio-keys`, sensors on I²C); `chosen` and `aliases` |
| **Cannot** | register layout and reset values; behaviour; reset ordering; implicit SoC internals (often omitted, binding-specific); CPU feature detail beyond `compatible`; boot ROM and firmware loading; anything outside the board (hosts, networks, other simulators, motors); timing |
| **Also** | the DTS sources disagree: Linux and Zephyr use different bindings for the same SoC, and Zephyr needs `cpp` with `dt-bindings` includes |

SVD (I, from the CMSIS-SVD format) gives:

- peripheral base and `addressBlock`;
- `<interrupt>` name and number;
- registers, fields, `resetValue`/`resetMask`, access,
  `enumeratedValues`, `dim`, `derivedFrom`, clusters;
- `<cpu>` (endianness, `nvicPrioBits`, FPU/MPU).

It has no clock tree, pin mux, DMA request lines or memory sizes. **I:**
DTS and SVD complement each other, and both state the base address and
IRQ, which gives a consistency check. QEMU has no SVD tooling (O `rg -il
svd hw include scripts docs` found nothing). The Register API
(`include/hw/core/register.h:34-60`) is the target for generated tables
(see the existing notes and E5).

### External interconnect primitives (O, by listing files)

| Port kind | Existing QEMU mechanism | Gap |
|---|---|---|
| UART/terminal | chardev `socket`, `pty`, `udp`, `file`, `hub`, `mux`, `ringbuf` (`chardev/*.c`) | none |
| Ethernet | netdev `stream`, `dgram`, `socket`, `vhost-user`, `tap`, `passt`, `user`, `hub` (`net/*.c`) | Wi-Fi medium (E9) |
| CAN | `net/can/can_core.c`, `can_socketcan.c` | cross-process CAN link (I) |
| USB | `hw/usb/redirect.c` (usbredir over a chardev), `host-libusb.c` | none for host-side attach |
| Display/input | `ui/dbus*.c`, VNC, Spice | small SPI/I²C displays need a model (E6) |
| GPIO/IRQ | `qdev_intercept_gpio_out` (`system/qtest.c:354-361`), `qemu_irq_set_observer` (`include/hw/core/irq.h:101`). qtest `irq_intercept_*`/`set_irq_in` (`qtest.c:235-259`) allows **only one device per process** (`:415-420`) | **new GPIO bridge device needed** |
| Analog/sensor | per-device QOM properties, e.g. `tmp105` `temperature` (`hw/sensor/tmp105.c:412`), set with `qom-set` (`qom/qom-qmp-cmds.c:140`) | no generic ADC/analog port |
| I²C/SPI external parts | none | in-process Python peripheral (E6) or a bridge |
| Device in another process | `hw/remote/*` (x-remote, vfio-user; PCI) | MCU-bus equivalent missing |
| Control | QMP; `python/qemu/machine/machine.py:110` (`QEMUMachine`), `qtest.py` | — |

qemu-esp, behaviour reference only (Apache-2.0 docs, D9):

- A JSON board file wires `.wasm` "parts" to pins: `{"parts": {"button":
  {"module": "pushbutton.wasm", "pins": {"A": 9}}}}` (O
  `docs/guides/PARTS.md:168-180`). There are 19 example parts: buttons,
  sensors, a servo on PWM, an OLED, I²S, cameras and an EN-pin watchdog
  (O `:31-52`).
- The co-simulation protocol has an advisory `ClockSync` (O
  `proto/esp_cosim.proto:205-240`) and a lockstep
  `TimeClaim`/`TimeGrant`/`TimeWaiting` exchange. Host-sourced network
  traffic makes runs non-repeatable (O `:500-535`).
- An esp-emu chip appears as the SPI slave of a Renode machine over the
  co-simulation socket (O `tools/renode/README.md:1-40`). **I:** that is
  a precedent for cross-simulator bridges as port adapters.

## The proposed layering

Each layer has an owner, an output and an API surface.

| Layer | Owns | Inputs | Output / contract | QEMU/Python API surface |
|---|---|---|---|---|
| **L1 DTS (low-level)** | topology: CPUs, memory, peripheral instances, IRQ/clock/GPIO/bus wiring, board parts | pinned DTS sources (Zephyr/Linux/vendor) plus overlays; `cpp` | normalized **machine IR** (Python dataclasses): nodes, ports, edges | pure Python, no QEMU |
| **L2 SVD (gaps)** | register maps, reset values, fields and access per peripheral; IRQ and base cross-checks | pinned SVD | IR register blocks, plus a mismatch report | pure Python; later generates Register API tables (E5 U22) |
| **L3 Python machine/components** | alias table (compatible → QOM type plus property/reg/IRQ/clock mappers); overrides (another QOM type, a Python peripheral, an SVD-backed stub, `unimp`); firmware loading | IR plus alias table plus user overrides | a constructed machine inside one QEMU process | bindings: `qdev_new`, `qdev_prop_set_*`, `object_property_set_link`, `qdev_realize`, `sysbus_mmio_map`, `sysbus_connect_irq`, `qdev_get_gpio_in[_named]`, `qdev_connect_clock_in`, `create_unimplemented_device` (E3/E4) |
| **L4 Python composition** | components (an IR machine, an existing `-M` machine, an external simulator, a behavioural part, a medium), typed ports, links, process placement, run control | component specs | a running multi-process simulation | coordinator process: subprocess management, QMP, link protocol (D6), chardev/netdev/usb-redir/CAN backends, a new GPIO/analog bridge |

The IR/DTS/SVD layers are construction-time only: they establish the
low-level QEMU objects. Once the objects are built, the runtime MMIO
and execution path is C; the only Python on the runtime path is a
Python peripheral (E6) and connector/medium communication (E8). This
is the D18 performance boundary.

Ownership rules (I):

- L1/L2 data is never edited by hand inside QEMU. Overrides live in L3
  files that are versioned with the board definition (the same rule as
  D10 for generated trees).
- The IR is the only thing L3 consumes. DTS and SVD are optional per
  SoC, so a hand-written Python IR is legal. That keeps D3's
  "declarative schema plus Python overrides" valid.
- Precedence, highest first:
  1. explicit L3 override;
  2. aliased QOM model;
  3. SVD-backed stateful/POR block (warn, not fault; D3);
  4. `unimp` (logged with `LOG_UNIMP`).

  Unknown DTS nodes go to 3 or 4, as in `dts2repl`'s Tag fallback.

Process model (D1/U31) (I):

- L4 runs in a coordinator that does **not** import QEMU.
- Each machine component is one subprocess running either the pyqemu
  extension (L3 in process) or a stock `qemu-system-*` (an existing
  machine).
- No QOM pointer crosses a process; ports are named endpoints.
- In-process L3 without L4 stays available for single-machine tests
  (multi-instance note, Consequences).

How existing C/Rust machines become components (I):

- **(a) Whole machine.** `-M <name>` in a subprocess. Its ports are the
  stock backends (`-serial chardev:`, `-nic`, `-drive`, usb-redir) plus
  GPIO/analog via QOM paths: a bridge built on `qdev_intercept_gpio_out`
  taps lines after realize without changing the board, and `qom-set`
  sets sensor properties.
- **(b) SoC device.** A Python board instantiates an existing SoC
  container type (e.g. `TYPE_STM32F405_SOC`) as one node, then adds DTS
  board parts around it.
- **(c) Device.** An alias target in the table.

C and Rust are interchangeable at all three levels.

How the Python machine gets built in process. Options are in
"Machine construction mechanism".

Illustrative API (not a design, not run):

```python
soc = ir.from_dts("stm32f405.dts", overlays=[...]) | ir.from_svd("STM32F405.svd")
board = Board(soc, aliases=STM32_ALIASES).override("usart2", PyPeripheral(MyUart))
sim = Simulation()
a = sim.add(board, firmware="app.elf")                      # subprocess, pyqemu
b = sim.add(QemuMachine("netduinoplus2", kernel="b.elf"))   # existing C machine
sim.link(a.port("usart1"), b.port("serial0"))               # chardev-backed link
sim.attach(a.port("gpioa.5"), Led()); sim.attach(a.port("tim2.ch1"), DcMotor(...))
sim.run(mode="performance")                                 # sync modes: E10/D5
```

## Options and tradeoffs (no choice made)

### Overall shape

| Option | Description | Pros | Cons |
|---|---|---|---|
| A1 | **DTS canonical**: DTS is the definition; Python only aliases and overrides | maximum reuse of existing DTS | DTS gaps force escape hatches anyway; DTS dialect drift; licence of inputs |
| A2 | **IR canonical, DTS/SVD importers** (recommended) | keeps D3; DTS optional; testable without QEMU; hand-written IR for SoCs without DTS | one more format to define (U21) |
| A3 | **Generated C board**: DTS+SVD → C at build time, compiled into the fork | fastest, no Python at construction | static; C codegen to maintain; least dynamic |
| A4 | **Existing machines only plus composition** | smallest; ships early value | no new SoCs; limited GPIO/peripheral ports |
| A5 | **C fdt-generic machine** (Xilinx-style, I): DTB → QOM in C; Python supplies the DTB and alias table | construction stays in C (D11-friendly) | large C surface; upstream reception unknown (I); aliasing in C is less flexible |

### DTS parsing and compilation

| Option | Description | Pros | Cons |
|---|---|---|---|
| P1 | `cpp` + `dtc -@` → DTB, read in Python (pylibfdt, or a small FDT reader of a few hundred lines, I) | canonical compiler and validation; `-@` keeps labels in `__symbols__` | dtc is GPL and not built by QEMU (`tools=false`) and not on the host; the wrap is old (1.6.0); a pylibfdt build needs SWIG (I) |
| P2 | Python DTS parser on preprocessed source (Zephyr python-devicetree `dtlib`, BSD-3, as `dts2repl` uses it) | keeps labels and source locations for diagnostics; no dtc | new Python dependency; Zephyr flavour; still needs `cpp` |
| P3 | DTB through QEMU's libfdt via pxdgen bindings (D16 external-library mode) | no new dependency | only inside a QEMU process (contradicts the coordinator-side L1); C pointers in Python |
| P4 | Reuse `-dtb` | — | guest-facing only, does not construct anything (O `hw/arm/boot.c:480-496`); still relevant to *emit* a guest DTB for Linux-class targets (the virt pattern) |

### Machine construction mechanism (in process)

| Option | Description | Pros | Cons |
|---|---|---|---|
| M1 | One generic C machine type in the fork (e.g. `pyqemu-board`) whose `mc->init` calls one registered hook that drives qdev through the bindings | C callbacks stay in C; one barrier for Python exceptions (D4/D11) | fork-only C file; GIL and BQL ordering in init |
| M2 | Register `MachineClass` types from Python (Cython `class_init`/`init` callbacks) | most flexible | many C→Python callbacks; type registration is process-global (one-time init) |
| M3 | argv/QMP only: L3 compiles the IR into `-M <existing SoC board> -device … -global …` | no new C | cannot wire sysbus MMIO/IRQ (`sysbus.c:310`); only fits A4/O-A1 subsets |
| M4 | Generated C (A3) | — | — |

### GPIO/analog/bus ports

| Option | Description | Pros | Cons |
|---|---|---|---|
| G1 | New fork device "gpio-link": named in/out lines ↔ chardev messages with virtual timestamps; taps existing boards with `qdev_intercept_gpio_out` | — | new C device (upstream-sensitive); the intercept (`hw/core/gpio.c:161`) has qtest as its only in-tree caller (`system/qtest.c:360`), so its use outside qtest is unproven (U217/D44: G1 stays deferred) |
| G2 | qtest protocol | exists | one device per process (`qtest.c:415-420`); test semantics |
| G3 | In-process Python peripheral (E6) speaking the D6 link | uses E6 | depends on E6 and the GIL path |
| G4 | Per-device QOM properties via QMP `qom-set` | exists, for analog/sensors | not general |

### DTS/SVD input provenance

| Option | Description | Cons / note |
|---|---|---|
| L-a | vendor the inputs into the QEMU tree | licence review per file (Linux DTS GPL-2.0 or dual MIT; Zephyr Apache-2.0; vendor SVD licences vary, I) |
| L-b | fetch and pin per user | reproducibility needs hashes |
| L-c | only the pyqemu package ships them, outside QEMU | — |

## Signed decisions (D18-D22, 2026-12-09)

1. **D18: A2.** The IR is the contract. DTS and SVD are importers. The
   IR/DTS/SVD layers are construction-time; runtime is C, with Python
   only in peripherals (E6) and connectors (E8). Bring in A4 early as
   the first L4 consumer (existing `-M` machines as components). Keep
   A3/A5 as later performance or upstream options.
2. **D19: P1.** `cpp` + `dtc -@` to a DTB, read by a small Python FDT
   reader. Provision dtc by a gated build-time dtc under the relevant
   option (the `pc-bios/dtb` precedent) or a system dtc; no
   unconditional dependency. P2 is a diagnostics-only extra; P3/P4 are
   not the construction path.
3. **D20: M1.** One generic C machine type with one registered
   construction hook, keeping D11's "no Python exception crosses C"
   boundary to one hook. M2 may be revisited later.
4. **D21: G3 first.** In-process Python peripherals provide the first
   ports; G1 is deferred until cross-process GPIO/analog is needed; G2
   is tests only; G4 covers analog/sensor QOM properties.
5. **D22: L-b.** Pin upstream DTS/SVD URLs and keep a local catalog with
   hashes. Do not vendor inputs into QEMU until each file has a
   D9-style record.

## Proposed sequence (adjusted pyqemu agenda)

| # | Stage | Epic | Change from the current plan |
|---|---|---|---|
| 0 | Analysis: U3 addendum, U5 plan, user review | E1 | adds DTS/composition dossiers |
| 1 | pxdgen: contract, fixtures, refactor (U6-U8, U53-U97) | E2 | unchanged. libfdt headers join the D16 external-library set only if P3 is ever chosen |
| 1P | **Parallel, pure Python, no bindings:** IR draft, DTS importer (P1), SVD importer, cross-check report, alias-table format. Oracle: one SoC that already exists in QEMU (e.g. `stm32f405_soc.c` addresses `:172-276`), comparing the DTS+SVD IR with the C memory map | E5 (U21/U22 scope) | **new parallel track**; U21's schema becomes "IR plus alias table plus precedence" |
| 1Q | **Parallel:** L4 v0 over stock `qemu-system-*` with `python/qemu/machine`, QMP, chardev/netdev links between two existing machines | E8 (U36/U37 scope) / E7 | **new early track**; exercises D1/D6 without bindings |
| 2 | Low-level bindings (U11-U13): include the qdev, sysbus, irq, clock, chardev and `unimp` surface listed in L3 | E3 | adds the construction surface to U13 |
| 3 | High-level API (U16-U20) plus the M1 construction hook | E4 | adds the hook machine |
| 4 | Machine from IR: U23 overrides, U24 construct the 1P SoC from IR and compare with the C board (same PC/registers), U25 fixtures | E5 | U24's target becomes "IR-built == C-built" |
| 5 | Python peripherals (U26-U30), usable as L3 overrides and L4 parts | E6 | unchanged |
| 6 | Isolation (U31-U35): component = process; existing `-M` machines as components | E7 | U31's global inventory adds the construction-path globals |
| 7 | Interconnect (U36-U40): typed ports, G1 gpio-link, media (switch, UART hub, CAN), external-simulator adapters (Renode external control, esp-emu co-simulation, Verilator) | E8 | adds the port taxonomy and G1 |
| 8 | Wi-Fi/BT as L4 media (U41-U44, D7) | E9 | framed as media components |
| 9 | Synchronization (U45-U49, D5): the coordinator as time master; quantum grants (esp-emu TimeClaim/TimeGrant and Renode quantum as behavioural references) | E10 | unchanged |

## Signed decisions (D18-D22, 2026-12-09)

| Decision | Resolution |
|---|---|
| **D18** | DTS role: A2; IR canonical, DTS/SVD importers; construction-time only. Amends D3's wording. |
| **D19** | DTS toolchain: P1 (`cpp` + `dtc -@` + Python FDT reader); gated or system dtc. |
| **D20** | Construction: M1 (one generic C machine + one registered hook); M2 later. |
| **D21** | Ports: G3 first (in-process Python peripherals); G1 later; G2 tests; G4 analog. |
| **D22** | Provenance: L-b (pinned upstream URLs + local hash catalog); no vendoring. |

## Risk register

L = likelihood, I = impact (H/M/L). All entries are inferred (I) unless
an O citation is given.

| ID | Risk | L | I | Mitigation | Early signal |
|---|---|---|---|---|---|
| R1 | Aliasing cost explodes: per-binding decoders for `interrupts` cells, clocks, pinctrl and buses. `dts2repl` needs 2821 lines, 580 mappings and 390 overlays (O) | H | H | one SoC family first; alias table as data plus small per-binding Python hooks; unknown node → SVD/`unimp` | 1P oracle diff size |
| R2 | DTS gaps and Linux-vs-Zephyr binding drift for the same SoC | H | M | IR-canonical (A2); one DTS source per SoC; overlays in L3 | importer warnings count |
| R3 | DTS↔SVD disagreement (base, size, IRQ, naming) | M | M | match by base address; mismatch report; explicit precedence | 1P cross-check |
| R4 | Licence of DTS/SVD inputs; vendor SVD redistribution terms | M | H | do not vendor (L-b/L-c); per-file record (D9) | first vendoring request |
| R5 | dtc not on the host and not built (`tools=false`, O `meson.build:2073`); old wrap (1.6.0, O); `cpp` and `dt-bindings` needed | H | L | Dβ; optional build-time dtc like `pc-bios/dtb` (O) | 1P setup |
| R6 | One machine per process (`current_machine`, O `boards.h:27`) and globals (`physmem.c:98-102`, `serial_hds`, `nd_table`, O) | certain | M | D1 subprocess; U31 inventory | — |
| R7 | Building from Python needs C→Python callbacks in init (GIL/BQL, exceptions) | M | H | M1 single hook; D4/D11 barrier | U24 crash logs |
| R8 | `qemu_init` exits through `error_fatal` (O `vl.c:2868`), so an in-process failure kills Python | H | M | validate the IR in the coordinator; subprocess | — |
| R9 | sysbus devices are not user-creatable (O `sysbus.c:310`), so the CLI/QMP-only path (M3) cannot build MCUs | certain | M | M1 | — |
| R10 | Clock and reset semantics vary per QEMU model; many MCU models ignore clocks | M | M | alias mappers declare clock support; warn | U24 |
| R11 | Upstreamability: a DTS-driven construction or hook machine may never be accepted upstream (unverified) | M | M | keep it in the fork/package; upstream only generic pieces (e.g. a GPIO bridge) through human-written series | maintainer feedback |
| R12 | Cross-process GPIO/analog latency and non-determinism; host-time arrival (O `esp_cosim.proto:500-508`) | H | M | virtual timestamps on links now; lockstep in E10 | 1Q measurements |
| R13 | Existing machines expose few ports; tapping GPIO after realize depends on the device | M | M | G1 via `qdev_intercept_gpio_out` (O `qtest.c:354-361`; qtest is its only in-tree caller, D44: deferred); G3 Python peripheral IRQ outputs and link ports (U217) for Python-modelled devices; verify per board | 1Q/E8 tests |
| R14 | Renode-breadth scope creep (Monitor-like language, analyzers, robot) | M | M | explicit non-goals | — |
| R15 | SVD quality and dialect (`dim`, `derivedFrom`, clusters; vendor bugs) | H | M | E5 fixtures (U25); typed errors | U22 |
| R16 | E2/E3 slip blocks L3 | M | H | 1P/1Q run without bindings | E2 progress |
| R17 | Confusing the hardware DTB with the guest DTB (Linux-class targets) | M | L | IR emits the guest DTB separately (virt pattern, O `virt.c:404-420`) | — |
| R18 | Python peripherals/connectors on the runtime path (E6/E8); the IR/DTS/SVD construction layers are not hot (D18) | M | M | D4 measure-first; SVD-backed blocks stay in C tables | U30 |
| R19 | Input DTS/SVD files are prototype-quality like the generated `.pxd` trees (hand-patched) | M | M | overrides only in L3 files; inputs pinned by hash | — |

## Unverified

- Xilinx's `fdt_generic` machine and its upstream reception are inferred,
  not read.
- pylibfdt's build needs (SWIG) and the licences of vendor SVD files are
  inferred.
- GPIO tapping with `qdev_intercept_gpio_out` under TCG on a running
  board was read, not run.
- The renode-docs repository and pyrenode3 are not in the tree and were
  not read.
- No Renode test or QEMU build was run; no DTS/SVD file was parsed.

## References

- [`renode-model.md`](renode-model.md) — the Renode component/setup
  addendum and the earlier machine/SVD/peripheral analysis
- [`pyqemu-prototype.md`](pyqemu-prototype.md) — qemu-old build and
  module lessons
- [`qemu-esp-wifi-bt.md`](qemu-esp-wifi-bt.md) — Wi-Fi/BT behaviour and
  the host-bridge boundary
- [`multi-instance-isolation.md`](multi-instance-isolation.md) — D1
  consequences
- [`qemu-global-state.md`](qemu-global-state.md) — U31 inventory
- [`pxdgen-contract.md`](pxdgen-contract.md) — D10/D11/D15 output rules
- [`stm32mp1-bringup.md`](stm32mp1-bringup.md) — STM32MP1 bring-up
  (qemu:U342/U344): multi-CPU pyqemu-board, TrustZone NS/S views,
  shared memory M1/M2, boot schema, DTS-DTB importer, device inventory;
  builds on this plan's layers without changing the signed choices
- `.agents/decisions.md` — D3, D8, D9, D11, D17
- `.agents/handover/E1.md`, `E5.md` — epic context