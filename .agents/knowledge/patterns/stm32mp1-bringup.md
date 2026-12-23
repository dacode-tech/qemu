# STM32MP1 bring-up: multi-CPU, TrustZone views, shared memory, boot, DTS/DTB, devices

Store: qemu:U342/U344 · Epic: E11 · Decisions: D18-D22, D1, D4, D20,
D27, D44, D59-D64 · Status: design analysis from heavy-explorer report
(user review pending); no code.

This note is written from the read-only heavy-explorer report
`qemu:U342` (produced against canonical `pyqemu` at `ca8680919f`). It
contains no production code and records no sign-off beyond the cited
decisions. D59-D64 are recorded in `.agents/decisions.md` (commit
`92dc355783`, signed 2026-12-23); they are cited by id.

Legend carried over from the report: **R** = read in the tree,
**I** = inference, **U** = unverified (from memory or external spec).
The high-traffic citations were re-checked in this worktree at
`ca8680919f`; the one corrected line reference is noted where it
appears (`cpu-common.c` in section 1). No build or test was run: the
report found no configured build tree (`build/` has no `meson-info`)
and `which dtc` not found.

## When to Use

Before planning or implementing E11 STM32MP1 bring-up and the generic
capabilities it depends on: multi-CPU `pyqemu-board` (D59), TrustZone
NS/S memory views and execution (D61), shared memory M1/M2 (D60), the
boot schema and firmware flow, the DTS importer with cached prebuilt
DTB (D63), the STM32MP1 peripheral inventory (D62), and the waves in
section 8. The layering rule in section 0 governs which change goes in
which layer; the open choices in section 9 must be reviewed by the
user before the corresponding code is written.

## 0. Layering rule (user direction)

The user set the layering up front:

- **(a) `pyqemu-board`** — generic machine-builder primitives only:
  N CPUs, address-space views, RAM (including fd-backed RAM),
  link-valued properties, firmware loading into a view, per-CPU reset
  state, generic GPIO/IRQ, clocks and buses. `pyqemu-board` stays a
  generalised machine-builder interface and must not hard-code
  platform specifics beyond a generic mechanism parameterised by the
  machine setup.
- **(b) `MachineIR`/`construct` schema** — the generic schema that
  names those mechanisms: views, links, CPU outputs, boot section,
  shared RAM. It holds no vendor names.
- **(c) Platform-specific STM32MP1 implementation** — lives only in
  the machine file, alias table and device models: secure assignments,
  PPI and IRQ numbers, ROM stub, boot media, register maps.

The same three-part split is used throughout sections 1-6 below.

## 1. Multi-CPU pyqemu-board for 2×Cortex-A7

### 1.1 Blockers today (R)

- `pyqemu/qemu/pyqemu-board.c:643` sets `mc->max_cpus = 1`;
  `pyqemu/board.py:246` sets `_MAX_CPUS = 1` and
  `pyqemu/board.py:1677-1679` enforces it in `add_cpu`;
  `pyqemu/construct.py:286` and `:820-825` do the same.
- The argv has no `-smp`: `pyqemu/qemu/_qemu.pyx:4069-4072` builds
  the argv, and `pyqemu/board.py:305-342` only adds `-m`, `-rtc` and
  `-icount`.
- `-smp` is parsed before the accelerator starts
  (`system/vl.c:3849`, then `:3857`). With MTTCG, TCG sizes its
  contexts from `smp.max_cpus` (`accel/tcg/tcg-all.c:128-141`;
  `tcg/tcg.c:1814-1822`). A context beyond that limit hits the assert
  at `tcg/tcg.c:1291`. The CPU count must therefore be in the argv
  before `qemu_init()`; it cannot be decided inside the hook.

### 1.2 (a) Generic pyqemu-board primitives

- Raise `max_cpus` to a generic limit (choice open, DX3). Keep
  `default_cpus=1`. After the hook returns, `pyqemu_board_init` checks
  that realized CPUs == `smp.cpus` and stores a hook error otherwise.
- `board.py`: add local/spawn options `cpus=N` (and optionally
  `max_cpus`), emitted as `-smp`. Add a `tcg_thread` option
  (`'single'` or `'multi'`, emitted as `-accel tcg,thread=`). Lockstep
  forces RR because icount disables MTTCG
  (`accel/tcg/tcg-all.c:128`).
- `_MAX_CPUS` goes; `add_cpu` checks against `smp.max_cpus` instead.
- `cpu_index` comes from realize order (`cpu-common.c:81-96` — the
  report cited `hw/core/cpu-common.c:86-89`; the assignment is in the
  top-level `cpu-common.c` at this commit). `mp-affinity` defaults
  from `cpu_index` (`target/arm/cpu.c:2193-2194`); `core_count`
  defaults from `smp.cpus` (`target/arm/cpu.c:2452-2454`).
- Per-CPU reset already works: `pyqemu/board.py:1693` calls
  `qemu_register_resettable` for each CPU. `Machine.cpus` enumerates
  every CPU (`pyqemu/board.py:2343-2351`).
- Add `CPU._connect_gpio_out`, mirroring `Device._connect_gpio_out`
  (`pyqemu/board.py:1254`), so CPU outputs can be wired.

### 1.3 (b) Generic IR schema

- CPU count = number of enabled `role=cpu` nodes. `ConstructionPlan`
  exports it so spawn/local receives `cpus=`; a mismatch with the
  option is a `SchemaError`.
- Allow a CPU as an IRQ source. `pyqemu/construct.py:1098-1100` and
  `:842-846` reject it today. Proposal: `IRQRef(device=<cpu>,
  kind='gpio', line=n or 'NAME[N]')`, reusing `_GPIO_LINE`
  (`pyqemu/construct.py:280`). Lowering goes through
  `CPU._connect_gpio_out`. The index is checked at build time; Arm has
  7 timer outputs (`target/arm/gtimer.h:13-20`,
  `target/arm/cpu.c:1281`) plus `'pmu-interrupt'`
  (`target/arm/cpu.c:1286`) and `'gicv3-maintenance-interrupt'`
  (`target/arm/cpu.c:1284-1286`).

### 1.4 (c) STM32MP1 specifics

- The machine declares two `cortex-a7-arm-cpu` nodes plus
  `a15mpcore_priv` with `num-cpu=2`.
- `a15mpcore_priv` already wires timers to PPIs 30/27/26/29
  (`hw/cpu/a15mpcore.c:98-115`). It sets
  `has-security-extensions` from cpu0's `has_el3` (`hw/cpu/a15mpcore.c:74-78`).
  It needs the CPUs realized first (`:74`, `:99`); the topological
  sort already puts CPUs first (`pyqemu/construct.py:1489-1490`).
- GIC outputs map to CPU inputs as IRQ `i`, FIQ `i+n`, VIRQ `i+2n`,
  VFIQ `i+3n` (`hw/arm/fsl-imx7.c:215-227`). The CPU input lines are
  listed at `target/arm/cpu-qom.h:35-41` and created at
  `target/arm/cpu.c:1278`. Today's IR can express this: a CPU is a
  valid link target (`pyqemu/construct.py:1823-1824`).
- Scalar CPU props: `reset-cbar`, `cntfrq`, `start-powered-off`,
  `has_el2`/`has_el3` (`target/arm/cpu.c:1314-1330`).
- So for the A7 the CPU-as-source extension is not needed. It is
  needed generically (standalone `arm_gic`, GICv3, PMU, RISC-V).

### 1.5 PSCI and secondary-CPU bring-up

- `psci-conduit` stays disabled unless the board sets it
  (`target/arm/cpu.c:1718-1720`). `virt` disables it when EL3 firmware
  is loaded (`hw/arm/virt.c:2967-2973`).
- Full boot: secure firmware provides PSCI. The secondary CPU starts
  running and parks in a platform ROM stub (section 4, part (c)).
- Direct boot: `arm_load_kernel` sets the conduit and
  `start-powered-off` (`hw/arm/boot.c:1256-1267`).

### 1.6 Implicit one-CPU assumptions to revisit

- `Coordinator.declare(peer_id, cpu_hz)` takes one frequency per peer
  (`pyqemu/link/coordinator.py:430-446`).
  `sync.icount_shift_for(hz)` assumes one core (`pyqemu/sync.py:110-122`).
- icount is one global counter summed over all vCPUs
  (`accel/tcg/icount-common.c:80-90`). **I**: in RR, each of N cores
  advances about 1/N per virtual ns. Shift policy needs a decision
  (DX11).
- OK already: vclock iterates every CPU with `CPU_FOREACH`
  (`pyqemu/qemu/pyqemu-vclock.c:123-150`).
- OK already: peripheral callback marking is per-thread TLS
  (`pyqemu/qemu/_qemu.pyx:480-495`). **I**: MMIO dispatch runs under
  the BQL, so callbacks from different vCPU threads are serialized.
- Test to change: `tests/pyqemu/test_highlevel.py:321-329` asserts
  that a second CPU fails.

### 1.7 Tests

New `pyqemu-smp-arm`: 2× A7 + `a15mpcore_priv` + an A32 ELF. CPU1
writes MPIDR and acknowledges an SGI from CPU0; the test checks RAM
after shutdown, under MTTCG and under icount RR. Add construct cases
for a `cpus`/IR mismatch.

## 2. TrustZone NS/S memory views and execution

### 2.1 QEMU already has (R)

- `has_el3`/`has_el2` exist only if the CPU has the feature
  (`target/arm/cpu.c:1610-1625`, `:1327-1330`). `cortex-a7` has EL2
  and EL3 (`target/arm/tcg/cpu32.c:403-404`).
- `secure-memory` is a strong link (`target/arm/cpu.c:1616-1620`).
  Without it the secure AS is the same as memory
  (`target/arm/cpu.c:2433-2441`). `ARMASIdx` is at
  `target/arm/cpu.h:2438-2444`; attrs select the AS at
  `target/arm/cpu.h:2686`.
- The GIC has `has-security-extensions`
  (`hw/intc/arm_gic_common.c:370`).
- `virt` pattern: a secure container holds sysmem at priority -1
  (`hw/arm/virt.c:2940-2951`). CPU links at `:3095-3100`. Secure RAM
  at `:2332-2344`. Secure UART/flash/GPIO at `:1513-1557`,
  `:1839-1916`, `:1633-1641`.
- Attribute-gating devices exist: `tz-ppc` (`hw/misc/tz-ppc.c:92`)
  and `tz-mpc`, an IOMMU with S/NS indexes (`hw/misc/tz-mpc.c:28-29`,
  `:429-455`).
- `arm_boot_address_space` picks the S address space when
  `secure_boot` is set (`hw/arm/boot.c:50-61`).

### 2.2 pyqemu lacks (R)

- Only one view: the default container is sysmem
  (`pyqemu/qemu/pyqemu-board.c:188-191`, `:298-299`).
- No unmapped root container: `add_container` always maps into a
  parent.
- sysmem has no owner, so it cannot be an alias target
  (`pyqemu/qemu/pyqemu-board.c:335-341`).
- Link-valued props cannot be set at the high level: `_set_prop`
  handles scalars only (`pyqemu/board.py:345-365`). The low-level
  `object_property_set_link` exists (`pyqemu/qemu/_qemu.pyx:1068`).
- IR `DeviceNode.props` is scalar-only.
- Memory read/write and `write_rom` go through `address_space_memory`
  with unspecified attrs (`pyqemu/qemu/_qemu.pyx:2269-2287`).
- The loader loads into `cpu->as`, which is the NS address space
  (`hw/core/generic-loader.c:151`). Secure-only RAM cannot receive a
  `FirmwareImage`.
- Link MMIO messages carry no attrs (`pyqemu/link/link.proto:210-225`).

### 2.3 (a) Generic pyqemu-board proposal

- `Machine.add_view(name, base='system'|None)`: a machine-owned root
  container, not mapped, plus its `AddressSpace`. The C side
  special-cases sysmem as a priority -1 subregion.
- Views are accepted wherever `container=` is accepted.
- Link props: `add_cpu`/`Device` props may take `Region`, `View` or
  `Device` values, set before realize with `object_property_set_link`,
  keeping the strong-link lifetime.
- `Memory(view).read/write(..., attrs=Attrs(...))`. Firmware load into
  a view (open decision DX4).
- Nothing here is named secure or non-secure. The same primitives serve
  x86 SMM and M-profile.

### 2.4 (b) Generic IR proposal

- New section `views`: `ViewNode(id, base, base_priority=-1)`.
  `MemoryNode.container` and `MMIOMapping.container` may name a view.
- `DeviceNode.links: Mapping[str, ref]`, e.g. `'view:s'` or
  `'memory:x'`. A CPU uses `links={'memory':..,'secure-memory':..}`.
- `FirmwareImage.view`.
- A firewall is an ordinary device: links to downstream regions plus
  gpio config lines.

### 2.5 (c) STM32MP1 specifics

- Which peripherals are secure, and the ETZPC DECPROT/TZC-400
  programming, are set at runtime by TF-A (**U**). Static views alone
  cannot express this.
- The per-access gate must be C (tz-ppc-like); the config registers
  may be Python. A Python peripheral cannot forward an access because
  callbacks cannot call QEMU (`pyqemu/board.py:1533-1547`). A
  Python-hosted device can gate itself on `Attrs.secure`
  (`pyqemu/peripheral.py:322-334`).
- Link across worlds: the secure bit is lost on the wire. Options: add
  an attrs field to `link.proto` (a D6 change) or use a fixed world per
  port.
- QEMU handles secure SVC reset at 0 or hivecs, Monitor mode, SCR.NS
  banking, the secure timer (`GTIMER_SEC`) and GIC group banking.

### 2.6 Bounded architecture-specific machine-builder survey

- **In v0**: generic views, link props and CPU-sourced gpio serve Arm
  A/R/M TrustZone (`idau` and `init-svtor` props,
  `target/arm/cpu.c:1695-1703`), AArch64 EL2/EL3/MTE `tag-memory`
  (`target/arm/cpu.c:1732`), x86 SMM (`/machine/smram`, CPU AS index
  1; `target/i386/tcg/system/tcg-cpu.c:30-45`, `:76-77`) and RISC-V
  hart arrays (`hw/riscv/riscv_hart.c:34-56`, `'memory'` link).
- **Deferred**: RISC-V PMP and H are CPU props only, no board
  primitive needed (`target/riscv/cpu.c:1621`, `:3076`). Deferred
  also: AIA/IMSIC per-hart MMIO, `riscv-iommu-sys`, OpenSBI
  `fw_dynamic` (`riscv_setup_rom_reset_vec` in
  `include/hw/riscv/boot.h:76`), GICv3 redistributors, PPC
  spapr/e500.

## 3. Shared memory M1 and M2

### 3.1 M1 — shared RAM via fd (D60)

- Current RAM uses `memory_region_init_ram_flags_nomigrate(..., 0)`
  (`pyqemu/qemu/pyqemu-board.c:392`).
- `memory_region_init_ram_from_fd`/`_file` exist
  (`include/system/memory.h:1172-1235`), and `system/memory.h` is in
  the pxd manifest (`scripts/pxdgen-headers.txt:58`). They are not
  wrapped yet.
- `memory-backend-memfd` creates its own fd
  (`backends/hostmem-memfd.c:87`), so it cannot adopt one from the
  coordinator. A backend object is also refused as an alias target
  (`pyqemu/qemu/pyqemu-board.c:335-341`).
- (a) A new region kind `RAM_FD` (`fd`, `offset`, `RAM_SHARED`) in
  `pyqemu_board_add_region`, exposed as
  `Machine.add_shared_ram(name, base, size, fd|path, offset,
  container=)`. Per-instance windows are aliases of it, which already
  work.
- Handoff: the coordinator calls `os.memfd_create` and `ftruncate`.
  The fd goes to children through the existing `pass_fds`
  (`pyqemu/board.py:2784-2795`). The config JSON
  (`pyqemu/board.py:2650`, serialized at `:2668`, read in
  `_child_main` at `:3698`) carries `{name, fd, size}`.
- (b) `MachineIR` `shared_memory`: `SharedRAM(id, size)` plus
  per-instance mappings.
- Caveat (R): serial TCG lowers atomics to non-atomic ops
  (`tcg/tcg-op-ldst.c:83-84`, `:884`). Cross-process LDREX/STREX on
  shared RAM is not atomic under icount/RR.
- Caveat (I): dirty and code tracking is per process. Remote writes do
  not invalidate local TBs, so code must not execute from shared
  memory unless the TB cache is flushed at a release point.
- Caveat (I): icount is per process. Migration would copy shared RAM;
  mark it unmigrated (decision, DX6).

### 3.2 M2 — link MMIO windows and the synchronous proxy question

- `LinkPort` `mmio` exists (`pyqemu/peripheral.py:337-400`).
  Initiator operations are asynchronous (`pyqemu/peripheral.py:99`,
  `:565-582`), so a guest load cannot be forwarded synchronously by
  that path.
- Options: an event-mirrored state device, or a synchronous blocking
  proxy following the mpqemu precedent
  (`hw/remote/mpqemu-link.c:36-79` drops the BQL and waits). Decision
  DX7.

### 3.3 Tests

Two spawned children share a memfd: A writes and B reads after a link
barrier. Alias windows are refused outside the permitted range. M2: an
IPCC-like doorbell over link ports.

## 4. Boot schema and firmware flow (D61)

### 4.1 Current state (R)

- `FirmwareImage` supports elf/raw plus a loader with `cpu-num`
  (`pyqemu/construct.py:1835-1852`). The ELF target table is
  `pyqemu/construct.py:297-304`.
- `kernel`, `initrd`, `dtb` and `firmware` are refused
  (`pyqemu/board.py:247-259`).
- There is no `arm_load_kernel`, PSCI or boot protocol.
  `hw/arm/boot.h` is not in `scripts/pxdgen-headers.txt`.

### 4.2 (a) Generic pyqemu-board

- Generic: per-CPU reset PC; firmware into a view; ROM blob (exists:
  `add_rom` + `write_rom`).
- Direct boot through a target C helper that fills `arm_boot_info` and
  calls `arm_load_kernel`. It needs `ms->kernel_filename` etc.
  (`hw/arm/boot.c:1203-1207`) set through a typed API, not by widening
  `WRITABLE_PROPS` (D27).

### 4.3 (b) Generic IR boot section

`boot: BootSpec(mode='firmware'|'direct', entry_cpu,
images=(FirmwareImage...), direct=DirectBoot(kernel, initrd,
dtb=ref, cmdline, secure_boot, psci_conduit))`.

### 4.4 (c) STM32MP1 full boot flow

- Skip the boot ROM: load the TF-A BL2 STM32 image (header parsed by
  the machine file, **U**) into SYSRAM and set CPU0's PC. CPU1 runs a
  ROM stub at 0 that polls the TAMP backup registers (**U**).
- BL2 loads the FIP (OP-TEE or SP_min, then U-Boot) from SDMMC
  (**U**), so an SD model and image are needed.
- TF-A auth (`TRUSTED_BOARD_BOOT`) can be disabled at build time
  (**U**). The ROM header signature check is skipped because the ROM
  is not emulated.
- DDR init and RCC polling need stubs that report ready.
- Direct kernel/initrd/dtb boot remains an optional machine-definition
  mode (D61).

## 5. DTS importer and cached prebuilt DTB (D63)

### 5.1 What exists today (R)

- `cpp` + `dtc -@` + hash cache keyed by inputs, flags and tool
  identity: `pyqemu/catalogue.py:89-107`, `:918-1000`
  (`DtbArtifact` at `:558`).
- Stub-tested: `tests/pyqemu/test_catalogue.py:9-12`, `:547-586`.
- `AliasEntry` and mappers: `pyqemu/ir.py:755-808`.
- `resolve_aliases` does not apply mappers yet; it warns
  `ALIAS-MAPPER-UNUSED` (`pyqemu/construct.py:358-415`).

### 5.2 What is missing

- FDT reader.
- Mapper application: `reg` plus the `ranges`/`#cells` translation.
- Interrupt-specifier decoding per controller (GIC 3-cell, SPI/PPI).
- Clock phandles.
- `cpus`, `memory` and `reserved-memory` nodes.
- `status` vs `secure-status` (`hw/arm/virt.c:1553-1557`).
- `chosen` goes to the boot schema.

### 5.3 dtc provisioning

The report ran `which dtc` and found none installed. Options: a system
`dtc`, or a gated option that builds `subprojects/dtc` with
`tools=true`. Its `meson_options.txt:1` defaults `tools` to true, but
QEMU forces `tools=false` (`meson.build:2073`). Precedent:
`pc-bios/dtb/meson.build:10-24`. Decision DX9, under D63/D19.

### 5.4 Proposed importer API and tests

- `pyqemu/dts.py` with `read_fdt(bytes)->FdtTree` and
  `import_dtb(DtbArtifact, aliases)->DtsImport(machine (partial
  MachineIR), dtb, node_map, diagnostics)`. The cached DTB is reused
  for direct boot. Stdlib only; no pylibfdt.
- Tests: a synthetic DTB, plus mapper and cross-check cases against
  `pyqemu/svd.py:504`.

### 5.5 IR gaps this importer exposes

views/`secure-status`, links, CPU-sourced IRQs, PPI per-CPU lines,
clock index cells, `chosen`/aliases, DMA references.

## 6. STM32MP1 device and peripheral inventory

### 6.1 Existing STM32 IP in the tree (R)

- `cortex-a7`: `target/arm/tcg/cpu32.c:395-408`.
- GICv2 + MPCore private block: `hw/cpu/a15mpcore.c`.
- Similar STM32 IP: `hw/gpio/stm32l4x5_gpio.c` and
  `hw/char/stm32l4x5_usart.c`. **I**: they could be extended as MP1
  variants.
- `hw/ssi/stm32f2xx_spi.c` (v1 IP).
- `hw/sd/pl181.c` (base of the SDMMC, but no IDMA).
- `hw/usb/hcd-dwc2.c`.
- `hw/arm/armv7m.c` (M4; needs the `'memory'` link at `:287` and
  `:555`, i.e. the link-prop gap).

### 6.2 Missing, with recommended implementation

- RCC, PWR, BSEC, TAMP, STGEN, IWDG, DDRCTRL/PHY: `svd_stub` with
  hooks (regblock); RCC moves to C once clocks must drive devices.
- ETZPC and TZC-400: C gate plus config.
- SDMMC2-variant, ETH DWMAC4, I2C v2, SPI v2, DMA/MDMA: C qdev (hot
  path).
- IPCC, RNG, RTC: Python.
- HSEM: one owner plus a synchronous path.
- EXTI: per-core outputs over link `irq` ports.
- STPMIC1 on I2C: C. Python cannot be an I2C slave.

### 6.3 SVD provenance open question

STM32MP157 SVD source not pinned. The Renode overlay references
antmicro's `STM32MP157x.svd.gz` with unknown provenance
(`renode/tools/dts2repl/dts2repl/overlay/st,stm32mp157.repl:1-9`;
Apache-2.0 tool, idea only) — **U** here: the `renode/` tree was not
found in this checkout, so the path is not verified. Record per D22.
D62 covers the user's own models. Open decision DX12.

### 6.4 Link mapping for the M4 second instance (D59/D60)

- IPCC halves; HSEM and RCC accessed by the M4 through M2; MCU
  SRAM/RETRAM through M1; M4 hold/reset over a gpio port.
- Remoteproc writes M4 code into shared RAM, so the M4 instance needs
  a TB flush on release (**I**).

### 6.5 Risks

TF-A DDR/clock polling, PMIC absence, SD boot media, OTP contents,
CNTFRQ vs STGEN (`cntfrq` prop, `target/arm/cpu.c:1318`), secure
assignment.

## 7. Tests and verification approach

- No test, build or serial run was performed for this analysis (see
  the note status header).
- Verification for each wave is listed in section 8. Verification
  shape follows
  [`qemu-build-and-test`](../workflows/qemu-build-and-test.md):
  narrowest test first, `scripts/checkpatch.pl` on C patches, sanitizer
  run for lifetime/hotplug/reset/migration changes.
- Multi-CPU: new `pyqemu-smp-arm` (MTTCG and icount RR), construct
  mismatch cases, and the changed `test_highlevel.py:321-329`.
- Views/link props: `pyqemu-memory-arm` plus a secure-view test.
  Deep-dive items still to cover: lifetimes of views, aliases and link
  props; loading into the secure view; per-access firewall cost and
  placement; FIQ wiring; `Attrs` and `requester_id` for DMA masters;
  the link losing attrs; `secure-status` in DTS; TB staleness on shared
  code; ROM-stub CPU1 bring-up; multi-core icount pacing.
- DTS: new `pyqemu-dts` plus cross-check cases against `pyqemu/svd.py`.
- M1: new two-child shared-memfd test. M2: IPCC-like doorbell over
  link ports.
- Boot: manual bring-up check that the boot log reaches BL2 and BL32,
  then U-Boot.

## 8. Task decomposition (proposed waves W1-W5)

From report section 7; roster names are the orchestrator's default or
heavy implementer roles. Dependent work waits for the next wave.

| Wave | Epic | Roster | Scope (file set) | Verify |
|---|---|---|---|---|
| W1 | E4 | default | Multi-CPU board: `pyqemu/qemu/pyqemu-board.c`, `pyqemu/board.py`, `pyqemu/qemu/_qemu.pyx` (args), `pyqemu/construct.py` | `meson test pyqemu-highlevel-arm pyqemu-construct-arm` plus the new `pyqemu-smp-arm` |
| W1 | E4 | heavy | Views and link props: `pyqemu/qemu/pyqemu-board.c`/`.h`, `pyqemu/qemu/_qemu.pyx`, `pyqemu/board.py` | `pyqemu-memory-arm` plus a secure-view test |
| W2 | E5 | default | IR views/links/CPU-source/boot/shared_memory: `pyqemu/ir.py`, `pyqemu/construct.py`, `pyqemu/overrides.py` | `pyqemu-ir`, `pyqemu-construct`, `pyqemu-overrides` |
| W2 | E5 | default | DTS reader: `pyqemu/dts.py` | new `pyqemu-dts` |
| W3 | E7/E8 | heavy | M1 `RAM_FD` plus spawn handoff | a new two-child test |
| W3 | E8 | heavy | M2 sync proxy and `link.proto` attrs | — (covered by the two-child + doorbell tests) |
| W3 | E10 | default | Multi-core icount shift | — (SMP tests under icount RR) |
| W4 | E6/E11 | — | STM32MP1 stubs, ETZPC/TZC gate, IPCC; then SDMMC, I2C/PMIC, UART | — (device tests as added) |
| W5 | E11 | — | Boot (firmware view loader, direct-boot helper); then TF-A boot | manual: boot log reaches BL2 and BL32, then U-Boot |

## 9. Open decisions (DX1-DX12)

These are open choices from the report; they are not resolved here and
no sign-off is implied.

1. **DX1 — view model vs gate devices.** Add machine-owned views and
   link-valued props as generic primitives, or model secure/NS access
   with gate devices alone. STM32MP1's runtime TF-A programming of
   ETZPC/TZC means views are not sufficient by themselves.
2. **DX2 — IR link-prop shape.** `DeviceNode.links: Mapping[str, ref]`
   with `'view:<id>'`/`'memory:<id>'` references, or another encoding
   for CPU `memory`/`secure-memory` and device link props.
3. **DX3 — `-smp`/accel spelling, `max_cpus`, MTTCG default.** How
   `cpus=N`/`max_cpus` and `tcg_thread` map to `-smp` and
   `-accel tcg,thread=`; the generic `max_cpus` limit; whether MTTCG is
   the default.
4. **DX4 — firmware-into-view mechanism.** How a `FirmwareImage` loads
   into a chosen view (new loader path vs per-view address space in the
   board primitive).
5. **DX5 — direct boot via `arm_load_kernel` vs Python.** Use a target
   C helper that fills `arm_boot_info`, or perform direct boot from
   Python.
6. **DX6 — fd vs path handoff and the migration/exec policy for M1.**
   memfd handoff vs shared file path; migration marking; executable
   shared memory policy; TB flush rules.
7. **DX7 — M2 sync semantics.** Event-mirrored state device vs a
   synchronous blocking proxy following the mpqemu precedent.
8. **DX8 — attrs in `link.proto` (a D6 change).** Whether to add an
   attrs field to link MMIO messages or fix one world per port.
9. **DX9 — dtc provisioning.** System `dtc` vs a gated build-time
   `subprojects/dtc` with `tools=true` (D63/D19; none installed).
10. **DX10 — boot media and ROM stub.** SD model/image for the FIP, the
    CPU1 ROM stub address/behaviour (TAMP polling), and DDR/RCC
    ready-stub details.
11. **DX11 — multi-core lockstep shift.** `Coordinator.declare` and
    `icount_shift_for` currently assume one core; decide per-peer
    frequency and RR shift semantics for 2×A7.
12. **DX12 — MP157 SVD provenance.** Which SVD source is pinned under
    D22/D62 (ST source not pinned; the Renode overlay reference is
    unverified in this checkout).

## References

- `.agents/decisions.md` — D18-D22 (`pyqemu-adoption-plan.md:328-348`),
  D1, D4, D20, D27, D44; D59-D64 recorded in commit `92dc355783`
  (not in this worktree's base)
- [`pyqemu-adoption-plan.md`](pyqemu-adoption-plan.md) — layering
  (lines 208-263), signed D18-D22, risk register
- [`machine-definition-schema.md`](machine-definition-schema.md) — IR
  schema (views and boot extend section 2), DTS cache (section 3.4),
  alias mappers, overrides
- [`high-level-api.md`](high-level-api.md) — `Machine`/`CPU`/`Memory`/
  `Device`, M1 hook phases
- [`python-peripheral-api.md`](python-peripheral-api.md) — Python
  peripheral callbacks, `Attrs`, link ports (D4, D44)
- [`interconnect-protocol.md`](interconnect-protocol.md) — D6 link
  protocol, port kinds, mmio messages
- [`virtual-clock-hook.md`](virtual-clock-hook.md) — lockstep icount,
  multi-CPU round-robin caveats
- [`binding-boundary.md`](binding-boundary.md) — process model, spawn
  config and fd handoff
- [`pyqemu-vswitch.md`](pyqemu-vswitch.md) — D47-D52 link codec and
  E8 placement precedent
- `pyqemu/qemu/pyqemu-board.c`, `pyqemu/board.py`,
  `pyqemu/construct.py`, `pyqemu/ir.py`, `pyqemu/catalogue.py`,
  `pyqemu/peripheral.py`, `pyqemu/sync.py`, `pyqemu/link/coordinator.py`
- `hw/cpu/a15mpcore.c`, `hw/arm/virt.c`, `hw/arm/boot.c`,
  `hw/misc/tz-ppc.c`, `hw/misc/tz-mpc.c`, `hw/arm/fsl-imx7.c`,
  `hw/arm/armv7m.c`
- [`.agents/knowledge/INDEX.md`](../INDEX.md) — local documentation index
