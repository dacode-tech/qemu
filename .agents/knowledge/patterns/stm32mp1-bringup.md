# STM32MP1 bring-up: multi-CPU, TrustZone views, shared memory, boot, DTS/DTB, devices

Store: qemu:U342/U344/U459 · Epic: E11 · Decisions: D18-D22, D1, D4, D5,
D20, D27, D44, D59-D64, D65-D76, D78-D84, D86, D87, D88, D89, D90 · Status: design
analysis from heavy-explorer report, user-reviewed 2026-12-24; DX1-DX12
signed as qemu:D65-D76; W4 landed 2026-12-25 (sections 4.4, 6.2, 8); W4
follow-up U383 (all 81 DECPROT gates) landed 2026-12-27 (section 6.2);
W4/W5 review outcomes in section 9. W5 stage-0 analysis done 2026-12-29
(qemu:U459, sections 4.5 and 8), D87 signed (qemu:D87, section 9) and
recorded by U462 (`5e4efe5eb1`); debug catalogue pins landed by U463
(`d03a9b6c91`). W5 S1/S2/S3 landed 2026-12-29/30: U460 (`b15c2fb94f`,
mask-ROM target/BOOT_CONTEXT/boot script/stub default), U461
(`e8f003189f`, I2C4/STPMIC1) and U469 (`0a9ec78be3`, DDRPHYC ZQ0SR0
ready value, BL2 through `BL2: Booting BL32` and OP-TEE early console);
U468/U469 closed. S4 diagnosis (`qemu:U472`, 2026-12-30): the OP-TEE
`0x33806ff0` abort is fixed by a staged TZC-400 narrow-read fix; OP-TEE
then stops in TIM15 clock calibration, and the guest system-reset write
is not acted on. D88 signed (qemu:D88, section 9): RCC tim15 kernel
clock output plus a TIM15 input-capture peripheral, and a generic pyqemu
guest reset-request path; `qemu:U472` implements them. S4+ stays open in
wave qemu:W67; the S4 docs pass was `qemu:U473` (U471 was S1-S3); section
4.5 has the S1-S3 results and the S4 stop point. W5 S4/S5 work landed
2026-12-30 as `62eb9f4b7f` (on `qemu/u472` base `cfc67c7318`): D88
TIM15/RCC/TIM, generic guest reset request, reset-reloaded
`Machine.load_data` ROM blobs and DK2 USER button implemented; boot
reaches U-Boot autoboot and Linux 6.18.37 `pinctrl@50002000`, then
Linux oopses reading GPIOZ, diagnosed as the false ETZPC DECPROT 6
gate (D90). D89 and D90 signed 2026-12-30 (section 9), recorded by
`qemu:U480`.  D90 B1 in the same landing: 80 DECPROT gates, GPIOZ the
C `stm32mp1-gpio` with `SECCFGR`; Linux registers the GPIOZ bank and
runs `/init` (systemd-udevd), then from ~161 s stalls in RCU on CPU1
because the LPTIM4 broadcast clockevent was an SVD stub.  U481
(`d1d790a1e5`, 2026-12-30) models it (Python `Lptim`, RCC
`lptim1_k`..`lptim5_k`, DK2 SoC IR wiring): the opt-in full-chain boot
reaches the serial login prompt (`stm32mp1unknown login:`) at ~319 s
guest time with 0 `rcu_preempt` stalls (was 23; section 4.5).

This note is written from the read-only heavy-explorer report
`qemu:U342` (produced against canonical `pyqemu` at `ca8680919f`). It
contains no production code; D59-D64 (commit `92dc355783`, signed
2026-12-23) and D65-D76 (signed 2026-12-24) are recorded in
`.agents/decisions.md` and cited by id.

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
which layer; the DX1-DX12 resolutions in section 9 are signed
(qemu:D65-D76), and the W4/W5 review outcomes (2026-12-24 and
2026-12-25, user) are in section 9.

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

- Raise `max_cpus` to a generic limit (D67). Keep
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

- `Coordinator.declare(peer_id, cpu_hz, cores=1)` takes the per-core
  clock and the core count; the total peer rate `hz * cores` drives the
  default icount shift (`pyqemu/link/coordinator.py`,
  `pyqemu/sync.py` `icount_shift_for(hz, cores=1)`). `Machine.spawn`
  passes the machine's effective CPU count (`cpus=`, default 1), which
  supersedes a declared `cores=`.
- icount is one global counter summed over all vCPUs
  (`accel/tcg/icount-common.c:80-90`). **I**: in RR, each of N cores
  advances about 1/N per virtual ns. Shift policy: D75 (`cores=N`,
  total-rate shift); implemented in E10 W3,
  with adaptive shift (D75 option 3) to be filed.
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
  a view (D68).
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
- Static secure map (G11, 2026-12-24, approved; narrowed by the user
  2026-12-25): only the boot ROM is permanently secure-only, mapped
  into the secure view alone. SYSRAM/BKPSRAM/TAMP/BSEC and the ETZPC
  DECPROT peripherals (all assigned indices gated since `qemu:U383`,
  `bbfbd607b0`: 81 then, 80 since D90 removed the false GPIOZ index 6;
  GPIOZ is secured by its own `SECCFGR`) are left to the gate/TZMA devices (`qemu:U380`, landed)
  and must be openable by firmware; the machine docstring does not
  derive the map from ETZPC reset defaults.
- The per-access gate must be C (tz-ppc-like); the config registers
  may be Python. A Python peripheral cannot forward an access because
  callbacks cannot call QEMU (`pyqemu/board.py:1533-1547`). A
  Python-hosted device can gate itself on `Attrs.secure`
  (`pyqemu/peripheral.py:322-334`).
- Link across worlds: the secure bit is lost on the wire. Options: add
  an attrs field to `link.proto` (a D6 change) or use a fixed world per
  port. Resolved by D72: a per-port `Attrs` template plus the
  initiator-side `pyqemu-attrs-gate` (implemented by `qemu:U357`).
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
  mark it unmigrated and refuse migration/snapshot (D70).
- **Status (U356, E7/E8 W3, 2026-12-24): implemented.** `RAM_FD` in
  `pyqemu_board_add_region()` (dup of the fd, `RAM_SHARED`, file-size
  and page checks, optional unmapped backing), a per-machine migration
  blocker on the first one, `pyqemu_board_flush_code()`;
  `pyqemu.shared.SharedMemory`/`SharedWindow`, `Machine.add_shared_ram`
  (`path=` raises `NotImplementedError`), `Machine.flush_code`,
  `Region.flush_code`, `PeripheralHandle.flush_code` (committed after
  the callback), `Machine.spawn/local(shared_memory=)` with the
  `pass_fds` handoff, and the `MachineIR.shared_memory` lowering.
  Details: `high-level-api.md` (Memory), `binding-boundary.md`
  (Process model).

### 3.2 M2 — link MMIO windows and the synchronous proxy question

- `LinkPort` `mmio` exists (`pyqemu/peripheral.py:337-400`).
  Initiator operations are asynchronous (`pyqemu/peripheral.py:99`,
  `:565-582`), so a guest load cannot be forwarded synchronously by
  that path.
- Hybrid (D71): event-mirrored state by default, plus a synchronous
  blocking proxy following the mpqemu precedent
  (`hw/remote/mpqemu-link.c:36-79` drops the BQL and waits) for
  HSEM-like devices.
- Status (U358, E8 W3, staged on `qemu/u358`): implemented.
  - Default, unchanged: doorbell/IPCC/EXTI-style devices keep their
    state per instance and mirror changes as level events on
    `irq`/`gpio` link ports plus asynchronous `mmio_read`/`mmio_write`
    (`pyqemu/peripheral.py` module docstring, "Sync semantics across
    the link").
  - Marked devices: `LinkPort(name, 'mmio', 'out', region=...,
    sync=True, deadline_ms=None)` makes that region a synchronous
    proxy of the one owner's served `in` port. The generic C side is
    the per-device sync slot of `pyqemu-peripheral`
    (`PyqemuRegionSpec.sync_proxy`, `pyqemu_peripheral_sync_*`,
    `pyqemu/qemu/pyqemu-peripheral.h`): the accessing vCPU releases the
    BQL, posts, and waits on a `QemuCond`; the child's
    `link-<id>-sync-<n>` thread takes the request without BQL/GIL, runs
    a blocking `PeerLink.mmio_read/write` with the deadline, and
    completes it. No STM32 name in generic code; HSEM appears only in
    `tests/pyqemu/sync_build.py`.
  - One owner: a region is local/served or proxied, never both, and by
    one sync port (`_link_ports`); the owner is the peer whose `in` port
    the proxy port is connected to.
  - Failure/teardown: no server (local machine, spawn without link),
    link down, deadline: MEMTX_ERROR; a thread that holds the GIL or
    runs a peripheral callback (the machine's thread in `build`,
    `Machine.memory`): MEMTX_ACCESS_ERROR at once (no deadlock with the
    link thread). `_PortService.stop()` and the device's retirement
    close the slot and wake every waiter; a late completion is stale.
  - Lockstep: the waiting vCPU does not reach its park, so the barrier
    waits for the round trip; the owner serves on its reader thread
    whatever its own lockstep state. Virtual time does not advance
    during the wait (the access is instantaneous in guest time).
  - Caveats: the waiter stays in its RCU read-side section (as mpqemu),
    delaying grace periods for up to the request deadline (the port's
    `deadline_ms`, at most `MAX_SYNC_DEADLINE_MS` = 60000, or the
    link's `DEFAULT_DEADLINE_MS` = 5000 when None), not just one round
    trip; there is no C-side timeout: the link deadline and the close
    or retirement are the only ways a wait ends; MemTxAttrs are not
    forwarded (D72 is a separate task); one request in flight per
    device (the slot serializes vCPUs and the monitor); every
    `sync_open()` is a new server epoch (a stale server's take ends,
    its completion is refused).
  - BQL continuity: an access to a proxy region releases the BQL. A
    main-loop timer, bottom half or DMA path that reaches a proxy region
    sees other threads run during its access; the main loop blocks for
    the wait (intentional, the mpqemu precedent). Map proxy regions only
    where guest CPUs (and the monitor) access them.
  - Lifetime: a waiting accessor that came through the flat view
    (`address_space_*`, TCG `cpu_exec`) is protected by RCU and the
    flat view's reference; a direct `memory_region_dispatch_*` caller
    with only the BQL must hold its own device reference.
  - Not tested: a retirement while an access waits (Python cannot
    destroy a device after machine-ready; the retirement shares the
    close's wake path, which is tested).

### 3.3 Tests

Two spawned children share a memfd: A writes and B reads after a link
barrier. Alias windows are refused outside the permitted range. M2: an
IPCC-like doorbell over link ports.

M1 is covered by `tests/pyqemu/test_shared_ram.py` and
`shared_build.py` (U356): `pyqemu-shared-ram-linked-<target>` (needs
protobuf) runs the two-child memfd exchange over a link doorbell with
B's refused windows (Python and C) and `path=`;
`pyqemu-shared-ram-<target>` runs the rest: migrate/savevm refusal,
`-only-migratable`, the stale-then-flushed code from shared RAM, two
refused flushes in one callback, the memfd seals and the IR lowering.

M2 status (U358): `tests/pyqemu/test_link_sync.py` with
`sync_build.py`, meson `pyqemu-link-doorbell-<target>` (the
event-mirrored IPCC-like doorbell, two children) and
`pyqemu-link-sync-<target>` (descriptor checks; the sync slot on a
local machine: GIL refusal, no server, block/wake with four concurrent
accessors, cancellation by close with a stale late completion, a
retired device; the two-child HSEM handover through the owner, a
monitor read through the proxy, the deadline against a stalled owner,
owner loss; the handover under icount lockstep).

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
  the machine file, **U**) into SYSRAM and patch CPU0's entry. The CPU0
  entry patch and BootAPIContext write are part of the machine
  file/ROM stub handoff below.
- W4 machine definition landed (`319cb955ff`, U368; updated by U380
  `7a59d81080`, U373 `3a13c1ea19`, U374 `7576ad5aef`, U393
  `90541e25be`, U383 `bbfbd607b0`):
  `pyqemu/machines/stm32mp157c_dk2.py` builds the Cortex-A7 instance IR
  from the pinned ST SVD — two `cortex-a7-arm-cpu`
  with EL3/EL2 and secure/nonsecure views, `a15mpcore_priv` GICv2 (256
  interrupts), ROM/SYSRAM/MCU SRAM/RETRAM/BKPSRAM plus 512 MiB DDR at
  `0xC0000000` with aliases over the 1 GiB window, one `svd_stub` block
  per SVD peripheral except RCC (`pyqemu.machines.stm32mp1.Rcc`, Python
  peripheral), BSEC/HSEM/IPCC/RNG/RTC/TAMP
  (`pyqemu.machines.stm32mp1_peripherals`, Python peripherals, U373),
  the ETZPC/TZC-400 C devices and FDCAN1/FDCAN2 (`stm32mp1-fdcan`,
  U423/U425, section 6.2), D74 ready hooks, hand-written DBGMCU
  block, and the narrowed G11 map (ROM only permanent; all 80 assigned
  DECPROT indices gated, U383/D90; GPIOZ by its `SECCFGR`).  The RCC
  `rtc_ck` clock output drives the RTC `rtc_ck` input through an IR
  `clock_in` `ClockRef` (`qemu:U393`): at reset `RCC_BDCR` selects no
  source and gates it, so firmware must program the RCC before the RTC
  calendar runs (a boot without TF-A must do so; `handoff_boot` does
  not).  `BOOT_PLACEHOLDERS` names the W5 image slots; no `BootSpec` is
  wired yet.
- Rewritten A32 ROM stub landed (`7576ad5aef`, U374; G2): source
  `pyqemu/machines/stm32mp1_rom_stub.S` is kept in tree and a build rule
  emits the flat blob `<build>/pyqemu/machines/stm32mp1_rom_stub.bin`
  with `build_by_default=false` until W5 wires `build()`; landed by S1
  (`qemu:U460`, `b15c2fb94f`, D87 D7(a)): `build_by_default:
  have_stm32mp1_rom_stub` (llvm-mc/llvm-objcopy found), alias
  `pyqemu-stm32mp1-rom-stub`, and the handoff is reached through the
  board's generic `MaskRomTarget` (`'rom'`, format `'stm32-v1'`,
  `Dk2Board.rom`; section 4.5).  CPU0 passes
  `r0=0x2FFC0000` and branches to the patched image entry; CPU1 enables
  GICD/GICC groups, PMR and SGI 0/8, sets `SCR.IRQ`, waits in WFI,
  reads `GICC_IAR`/EOI (not IFSR), and branches to TAMP BKP5 only when
  BKP4 holds magic `0xCA7FACE1` (else resumes WFI).  `stm32mp1_boot.py`
  parses and checksums the STM32 v1 image header, writes the 160-byte
  D74/G2 BootAPIContext at `0x2FFC0000` (public TF-A STM32MP15 148-byte
  layout documented separately; `auth_status=0x7CFDD351` per D74/G2,
  to check against the pinned image in W5 where TF-A STM32MP15 spells
  `AUTH_NO=0`), and loads stub at 0, image at `load_address - 0x100`
  and context at `0x2FFC0000`.  S1 (`b15c2fb94f`) added the pinned-BL2
  evidence to the docstring (D87 D4), `boot_handoff(context=)` and the
  DK2 `BOOT_CONTEXT` (SD=1, SDMMC1=1; D87 D2(a), D3).  D68 view loader,
  signed-image checksum tolerance and blob `build_by_default` were
  resolved by stage 0 and D87 (section 4.5: `MaskRomTarget`, strict
  checksum, stub built by default).  This keeps D74 2(a')
  and is needed so secondary cores boot through TF-A to Linux entry.
- Boot chain milestone (G13): bring up step by step from FSBL/TF-A
  (BL2) into OP-TEE (BL32), U-Boot and Linux.  BL2 loads the FIP
  (OP-TEE or SP_min, then U-Boot) from SDMMC (**U**), so an SD/eMMC
  model and image are needed.  The SDMMC2 C qdev (`d1ce0b51f4`, U370),
  the eMMC partition backing (`f15cf84a18`, U369), I2C v2 and STPMIC1
  (`5d0db15dd0`, U372) landed; machine wiring (SDMMC2, I2C4/STPMIC1)
  and the boot image are W5 (now landed: the DK2 microSD is **SDMMC1**
  per D84 and wired by `qemu:U444`/`U446`; I2C4/STPMIC1 by `qemu:U461`
  `e8f003189f`; the pinned image loads through the board's `'rom'`
  target and the S1-S3 boot reaches OP-TEE's early console, section
  4.5).  Do not use a direct-boot Linux smoke run
  as the first milestone: TF-A/OP-TEE services are absent and newer
  kernels hang.
- Target board is MP157C-DK2; BL32 is OP-TEE; prebuilt ST images are
  used (G1); pinned 2026-12-28 to the ST OpenSTLinux Starter Package
  7.0.0 archive, catalogue entry `stm32mp1-openstlinux` (section 6.3,
  SVD and firmware provenance).
- TF-A auth (`TRUSTED_BOARD_BOOT`) can be disabled at build time
  (**U**). The ROM header signature check is skipped because the ROM
  is not emulated.
- DDR init and RCC polling need stubs that report ready. The machine
  has the D74 ready values and mirror hooks, and the RCC Python
  peripheral reports oscillator/PLL ready bits following their enable
  registers (`pyqemu/machines/stm32mp1.py` module doc); its RTC clock
  model and `RCC_BDCR` write rules are there too.  The ready list is
  extended by `qemu:U469`: DDRPHYC `ZQ0SR0 = 0x8000014A` (ZDONE set,
  ZERR clear; D74 3(a) extension, section 4.5).
- Static secure map G11 narrowed (user decision 2026-12-25) and
  implemented (`7a59d81080`, U380): only the boot ROM is permanently
  secure-view-only (`SECURE_ONLY = ('rom',)`).  SYSRAM sits behind the
  ETZPC TZMA1 port, all 80 assigned DECPROT indices (81 before D90)
  behind a firewall driven by the ETZPC (`U383`, `bbfbd607b0`; 12
  reset-secure at reset, 3 SVD groups): 74 `pyqemu-attrs-gate` MMIO
  gates (75 before D90) and, since
  `qemu:U395`, 6 `pyqemu-attrs-iommu` IOMMU ports for the memories with
  an index of their own (BKPSRAM, SRAM1..4, RETRAM), TAMP/BSEC rely on
  their own register security (no DECPROT index), and the real TZC-400
  is in front of DDR (DECERR until firmware opens its filters).  See 6.2
  for details, 6.7 for the measured cost and W5 risks.
- Direct kernel/initrd/dtb boot remains an optional machine-definition
  mode (D61, D69), not the W5 gate.  D78 (2026-12-29, user, option 5
  with defaults) chooses a direct-boot machine variant: the high-level
  STM32MP157C-DK2 definition takes a direct-boot mode/run profile and
  assembles an IR variant with DDR as plain RAM at `0xC0000000` in
  system memory (no TZC firewall; the normal machine keeps the TZC),
  the ETZPC/peripheral security pre-opened for non-secure Linux as a
  hardcoded direct-boot profile (the ROM/secure-only permanence stays),
  and RCC/clocks plus `RCC_BDCR` (LSEON+RTCCKEN+RTCSRC=LSE,
  `0x00110021`) pre-configured in the machine definition construction
  path.  The generic D69 direct-boot lowering stays unchanged (largest
  system RAM, `write_rom` loads reloaded on reset, DTB patch, reset
  registers/PC, Arm firmware-reset EL drop, PSCI conduit + `/psci`);
  no new `DirectBoot` schema fields and no declarative reset-time
  register list.  The SoC/peripheral IR stays reusable and the
  high-level run script selects the direct-boot variant (like
  `build(can=...)`).  QEMU's PSCI emulation covers the standard TF-A
  services only in direct-boot mode (firmware boot unaffected); ST SIP
  SVC and OP-TEE services are not emulated — attempt a kernel boot
  first and add a direct-boot-only mock SMC handler only for ST SIP
  calls actually observed.  Implementation: `qemu:U417`.

### 4.5 W5 stage-0 pinned-image and boot-chain facts (`qemu:U459`, D87, 2026-12-29)

Stage-0 static analysis of the DK2 OP-TEE SD chain in the pinned
OpenSTLinux 7.0.0 archive (section 6.3). No machine was booted: every
boot outcome below is a prediction from the pinned binaries, DTS/DTB and
disassembly of the pinned BL2. Facts are **R** (read or command run in
`qemu:U459`) unless marked **I**/**U**.

**Pinned FSBL and FSBL STM32 v1 header** (`stm32mp1_boot.stm32_image_v1`
run on the member):

| item | value |
|---|---|
| member | `arm-trusted-firmware/tf-a-stm32mp157c-dk2-optee-sdcard.stm32` (229835 B, sha256 `dd2f3a8a…`) |
| magic / header version | 0x324D5453 / 0x00010000 |
| entry point | **0x2FFE8000** |
| load address | **0x2FFC2500**; the STM32 header sits at 0x2FFC2400 |
| image length | 229579; loaded image end 0x2FFFA5CB |
| payload_checksum | 0x007B21EB (= byte sum, **passes**) |
| option_flags / ecdsa_algorithm | 1 / 1; signature and public key all zero (**unsigned**) |
| binary_type | 0x10; TF-A `v2.14.8-stm32mp1-r1.0(debug):lts-v2.14.8-dirty(af70f52a)` |

The pinned FSBL is a **debug** build (INFO lines and the "debugging
purpose" banner are compiled in). Payload layout: 0x2FFC2500..0x2FFE1000
is zero padding; the BL2 DTB (FDT, 15700 B) sits at **0x2FFE1000**; the
BL2 code at 0x2FFE8000 is byte-identical to the ELF `.ro`+`.data`, and
the ELF RW/BSS reaches 0x2FFFF000. The image does not overlap the stub at
0 or the BootAPIContext at 0x2FFC0000..0x2FFC009F. The debug variant
`debug/debug-tf-a-…-sdcard.stm32` has load address 0 and is refused by
the parser (irrelevant to the chain). No checksum tolerance is needed
(D1: keep strict checksums).

**FIP** (`fip/fip-stm32mp157c-dk2-optee-sdcard.bin`, 2037510 B, sha256
`7da57045…`; TOC name 0xAA640001; entries match the pinned members):

| TOC offset | size | image (UUID prefix) | load address (fw-config `dtb-registry`) |
|---|---|---|---|
| 0x128 | 44 | tos-fw / BL32 OP-TEE header (89e1d005) | `tos_fw` 0x2FFC0000 (max 0x21000) |
| 0x154 | 94232 | extra1 / pager (9bc2700b) | OP-TEE header v2: pager at 0x2FFC0000 |
| 0x1716C | 487424 | extra2 / pageable (b17ba88e) | none (0xFFFFFFFF_FFFFFFFF) |
| 0x8E16C | 1330824 | nt-fw / BL33 U-Boot (a7eed0d6) | `nt_fw` 0xC0100000 |
| 0x1D2FF4 | 490 | fw-config (6ae10758) | — |
| 0x1D31DE | 124200 | hw-config / U-Boot DTB (d9f1b808) | `hw-config` 0xC0500000 |

The OP-TEE pager entry at 0x2FFC0000 overwrites the BootAPIContext area
once BL32 runs.

**FlashLayout, GPT and how TF-A finds images.** The pinned `flashlayout`
TSV matches `stm32mp1_media.py:60-66`: `fsbl1` 0x4400, `fsbl2`
0x44400, `metadata1`/`metadata2` 0x84400/0xC4400, `fip-a` 0x104400,
`fip-b` 0x504400 (empty), `u-boot-env` 0x904400, `bootfs` 0x984400,
then `vendorfs`/`rootfs`/`userfs`/`shrink`. TF-A reads the medium
**through the GPT, not fixed offsets**: `load_partition_table`,
`get_partition_entry` and `get_partition_entry_by_guid` are present;
the strings "metadata1" and "No partition with the uuid mentioned in
metadata" show metadata is found by partition name and the FIP by the
bank UUID in the FWU metadata (fip-a 4fd84c93). The FSBL itself is never
read from the card by BL2 (the mask ROM reads fsbl1/fsbl2; here
`handoff_boot` stands in). The TF-A SDMMC driver uses the FIFO only:
`plat_sdmmc2_use_dma` returns 0 (0x2fff3b3e), so BL2 does not use the
IDMA. The BL2 DTS has `chosen/stdout-path = "serial0:115200n8"` (UART4
`serial@40010000`), `mmc@58005000` okay (`bus-width 4`, vmmc-supply an
STPMIC1 regulator, **no `cd-gpios`**, so BL2 ignores card detect),
`i2c@5c002000` (`st,stm32mp15-i2c`, interrupts plus EXTI 0x18) with
`pmic@33` `st,stpmic1` okay, and `memory@c0000000` 0x20000000. The
U-Boot DTS uses SCMI over OP-TEE (`linaro,scmi-optee`), so U-Boot needs
a running OP-TEE; U-Boot is `2026.04-stm32mp-r1`.

**Firewall (fw-config `st-mem-firewall`).** 0xC0000000+0x1E000000 is
non-secure with `nsaid_permissions` 0x87FB87FB (bit 0 set: NSAID 0 may
read/write); 0xDE000000+0x02000000 is secure. So the SDMMC IDMA reaches
the TZC-400 as non-secure NSAID 0, which is allowed in non-secure DDR:
the `qemu:U458` expectation is that U-Boot and Linux IDMA pass without
`qemu:U456`. This is a prediction; the gate stays open until the S5 boot
log shows it.  Closed satisfied 2026-12-31 from
`/tmp/opencode/u481-boot.log`: U-Boot and Linux `mmci-pl18x` mmc0 IDMA
reach DDR with no `IDMATE`/`DECERR`/TZC failure (`qemu:U456` not
triggered, section 4.5).

**BootAPIContext from the pinned BL2 binary.** The 160-byte layout
(D74/G2) is read by pinned BL2 at only four places:

| BL2 location | offset | use |
|---|---|---|
| `stm32mp_save_boot_ctx_address` 0x2fff0dbc | 0..1 | boot interface |
| same | **0x4C (76)** | boot_action; only 0x0B (standby) is checked (0x2fff4338) |
| `bl2_el3_plat_arch_setup` 0x2fff1984 | **0x58 (88)** | auth_status |
| `stm32mp_io_setup` 0x2fff091a/0x2fff092a | 2..3, **0x90 (144)** | instance and boot partition |

Nothing past 0x93 is read, so the 160-byte size versus the public
148-byte layout does not matter. The D74/G2 private layout
(`boot_action` at 76, `stm32mp1_boot.py:116`) matches the pinned ST
TF-A; `boot_action` 0x09 is harmless (not 0x0B). `boot_interface` must
be **1** (SD): `cmp r5,#1` at 0x2fff099e, else "Boot interface %d not
supported" and a panic; instance 1 selects SDMMC1 0x58005000 (2 ->
0x58007000, 3 -> 0x48004000). The handoff defaults are wrong for this
image (`boot_interface_selected` 2 at `stm32mp1_boot.py:128`, `:243`;
`boot_interface_instance` 2 at `:244`); D2(a) fixes that with a DK2
board `BOOT_CONTEXT` (SD=1, instance=1) passed by `boot_handoff`
(`context=` passthrough in `stm32mp157.py:1532`; the script-level
`context=` already exists at `stm32mp1_boot.py:399`), with the SoC
defaults unchanged. `auth_status` is only logged: 0 is silent, 1 logs
"Bootrom authentication failed", any other value logs "…succeeded"
(0x2fff19a2..0x2fff19b0), so 0x7CFDD351 is non-fatal and prints
"succeeded" for the unsigned image (a real ROM on an open part with
option_flags=1 would report `AUTH_NO=0`). D3 keeps 0x7CFDD351 (D74/G2)
for unsigned images; signed images are assumed valid, with no ROM
signature verification now (optional ECDSA verification is debt
`qemu:U464`). D4 keeps the 160-byte context and this binary evidence as
BSD-3 facts.

**Boot flow.** TF-A programs `RCC_BDCR` itself (VSWRST pulse
0x2fff18cc-0x2fff18f2; `stm32mp1_clk_init` 0x2ffec604-0x2ffec634 writes
RTCSRC 17:16, RTCCKEN 20, LSECSSON 8); the `Rcc` model handles VSWRST
(`stm32mp1.py:462-467`) and write-once RTCSRC, so the old "`handoff_boot`
does not program `RCC_BDCR`" W5 risk is **downgraded** (D10): it matters
only for boots without TF-A, which D78 covers. Earlier no-timeout waits
before the console: PWR_CR1.DBP readback (0x2fff18c0-0x2fff18ca; the
`svd_stub` Register API keeps RW bits); BSEC_VERR 0x11/0x20 and
BSEC_IPIDR 0x00100032 (`bsec_probe` 0x2ffeb3a0; SVD reset values match);
TZC-400 part number 0x460 (`hw/misc/tzc400.c:91`). BL2 **never touches
the ETZPC** (no reference to 0x5C007000). BL2 configures the TZC:
`stm32mp1_arch_security_setup` sets region 0 S_RDWR before DDR init and
`stm32mp1_security_setup` sets region 0 S_NONE plus the fw-config
ranges; BL2 loads BL33 into non-secure DDR through non-secure MMU
mappings, so the TZC sees non-secure NSAID 0 and allows it. In this
chain BL32 is OP-TEE (there is no sp_min image), so the sp_min "R0SIZE
= pages-1" TZMA1 risk (`qemu:U406`) is **deferred / not exercised**
(D87/D10); OP-TEE writes TZMA1, verified at S4. SDMMC1 has no DECPROT
index; I2C4 is DECPROT 5 (`stm32mp15_etzpc.py:76`, reset-secure),
reachable by secure BL2 and OP-TEE. The ROM is secure-view-only. Console:
`dk2.construct(console={'kind': 'file'|'pty'|'socket', …})`
(`stm32mp157c_dk2.py:356-362`) connects UART4 (`stm32mp1-usart`, polled
when FIFOEN=0) to the `console` chardev; `build(console=…)` does the same
over spawn JSON (`SpawnedMachine.chardevs()['console']`). Without
`console=` output is dropped (`stm32mp157.py:117-118`) and spawn does not
attach one by default.

**Implementation choices (D87, section 9).**

- D5(a): S1 keeps the one-shot debug writes (`stm32mp1_boot.py:349-371`,
  secure view). They are not reloaded on reset (`Machine.load`,
  `firmware.py:201-217`, takes file paths only), and the model stores
  `RCC_MP_GRSTCSETR` without acting on it, so a guest reboot is not
  reproducible either way. Revisit reset-reloaded loading by S4, when
  OP-TEE overwrites SYSRAM.
- D6: generic `pyqemu.firmware.MaskRomTarget`, target `'rom'`
  (`Dk2Board.rom`, `FirmwareLoad` target `'rom'`, format `'stm32-v1'`),
  with the STM32MP1 adapter in `stm32mp1_boot`; a script owns the
  handoff through the board API (`qemu:U460`).
- D7(a): the ROM stub blob `build_by_default` flips to
  `have_stm32mp1_rom_stub` (llvm-mc/llvm-objcopy found).
  `pyqemu/machines/meson.build:28,34` are false today, so
  `default_stub_path` (`stm32mp1_boot.py:314-334`) raises unless the
  target was compiled or `PYQEMU_STM32MP1_ROM_STUB` is set. The stub
  source `stm32mp1_rom_stub.S` assembles to 212 bytes with the entry
  slot at 0x20.
- D8(a): generic SoC `i2c` map for I2C4 with `stpmic1` at 0x33 (like
  `uarts`/`sdmmc`), the model's one IRQ on EVT SPI 95, and ERR SPI 96
  unwired as debt `qemu:U465` (`qemu:U461`). `soc_ir` has no I2C map
  today (`stm32mp157.py:825-1015`): I2C4 is an `svd_stub` behind the
  DECPROT 5 gate, while `stm32-i2c-v2` (`hw/i2c/stm32-i2c-v2.c:668`,
  one IRQ at `:710`) and `stpmic1` (`hw/misc/stpmic1.c:48-78`,
  VERSION_SR 0x21) are built in. BL2 runs `dt_pmic_status`,
  `initialize_pmic` and `pmic_voltages_init` at 0x2fff1a2e-0x2fff1a4a
  after the console; the SDMMC vmmc regulator also goes through the
  PMIC; OP-TEE has `stm32_i2c_init`/`stpmic1_bind_i2c`; BL2 strings are
  "I2C device not ready", "Cannot initialize I2C", "Failed to access
  PMIC". Without I2C4 expect "ERROR: I2C device not ready" then a
  panic; with I2C4/STPMIC1 expect "INFO: PMIC version = 0x21",
  "INFO: Using SDMMC", "Instance 1", "Boot used partition fsbl1", the
  BL2 banner and "BL2: Booting BL32".
- D9: pin debug catalogue members `fsbl-elf`, `bl32-elf`, `uboot-elf`
  and `bl2-dts` (`qemu:U463`) for symbolized debugging. The unpinned
  evidence members are `arm-trusted-firmware/debug/tf-a-bl2-stm32mp15-stm32mp157c-dk2-optee-sdcard.elf`
  (sha `4a3a3253…`), `arm-trusted-firmware/dts/stm32mp157c-dk2-bl2-optee-sdcard.dts`
  (facd3824…), `arm-trusted-firmware/bl2/stm32mp157c-dk2-bl2-optee-sdcard.dtb`
  (c7e78654…), `optee/debug/tee-stm32mp157c-dk2-optee.elf` (entry
  0x2FFC0000, 922ccefc…) and the U-Boot/kernel DTS members.
- `BOOT_PLACEHOLDERS` (`stm32mp157.py:609-613`) still says "eMMC boot
  partition"/"eMMC user area"; S1 updates the text for the SD boot.

**First boot-attempt script shape (S1).** The hook builds the board with
the `console=` file chardev and the generated/snapshot SD card, then
loads the FSBL through the board's mask-ROM target with the DK2
`BOOT_CONTEXT`. The driver spawns `cpus=2` under `<build>/run python3 -m
pyqemu`, waits 30-120 s (the ASan+UBSan build is slow), reads the log,
and maps a silent PC with `info registers` against `llvm-nm -n` of the
pinned debug ELF:

```python
from pyqemu.machines import stm32mp157c_dk2 as dk2

def build(m):
    log, stub = ...   # build_args from the driver
    board = dk2.construct(m, console={'kind': 'file', 'path': log},
                          sdcard={'generate': {}, 'snapshot': True})
    board.rom.load(fsbl_member, format='stm32-v1', stub_path=stub)
    # MaskRomTarget: STM32 header parse, patch, BootAPIContext with the
    # DK2 BOOT_CONTEXT (SD=1, SDMMC1=1), stub at 0, image into SYSRAM.
```

Landed S1 shape (`qemu:U460`, `tests/pyqemu/test_stm32mp1_ostl_boot.py`):
`build(firmware=[{'target': 'rom', 'path': fsbl, 'format':
'stm32-v1'}])` or `board.rom.load(fsbl, format='stm32-v1')`;
`MaskRomTarget.load` takes no `stub_path` (the stub comes from the
build's `stm32mp1_rom_stub.bin` or `PYQEMU_STM32MP1_ROM_STUB`;
`Stm32Mp15MaskRom` accepts `stub_blob`/`stub_path` at construction, and
the DK2 `construct` uses the default lookup).

Log lines that prove BL2 started: "NOTICE:  CPU: STM32MP157… Rev.B"
(the actual pinned boot prints `CPU: STM32MP157CAC Rev.?`, `qemu:U467`),
"NOTICE:  Model: STMicroelectronics STM32MP157C-DK2 Discovery Board",
and "Bootrom authentication succeeded" only when auth_status is not 0
or 1. The silent pre-console steps are `bsec_probe`, the PWR DBP wait,
VSWRST, `stm32mp1_clk_init` and the TAMP nvram setup.

**Ordered stages (report section 4; S1/S2 = `qemu:U460`/`qemu:U461`,
wave `qemu:W67`):**

| stage | scope | verify |
|---|---|---|
| S1 | stub build default, DK2 `BOOT_CONTEXT`, `context=`/`boot_handoff`, `MaskRomTarget` (`rom`, `stm32-v1`), boot script, `BOOT_PLACEHOLDERS`; `pyqemu/machines/meson.build`, `stm32mp1_boot.py`, `stm32mp157.py`, new target script, `tests/pyqemu/test_stm32mp1_boot.py` | `meson test pyqemu-stm32mp1-boot-arm`; manual or opt-in (`PYQEMU_OSTL_TEST=1`) console shows the Model line |
| S2 | I2C4 `stm32-i2c-v2` in place of its stub (keep id and DECPROT 5 gate), `i2c-bus` BusNode, `stpmic1` at 0x33, IRQ on SPI 95 (D8); DK2 passes it; `tests/pyqemu/test_stm32mp157c_dk2.py` plan digests, new built-machine I2C test | `pyqemu-stm32mp157c-dk2-arm`, `stm32-i2c-test`; BL2 log "PMIC version = 0x21", "Using SDMMC / Instance 1" |
| S3 | BL2 through SD (GPT, FWU metadata, FIP), DDR init (D74 ready values, alias size check), TZC setup; fix model gaps found (SD short FIFO reads — ACMD51 8-byte SCR and CMD6 64-byte reads, not shown covered by `fifo-idma` at `tests/qtest/stm32-sdmmc-test.c:501`; DDR polls) | "BL2: Booting BL32"; `stm32-sdmmc-test` gains a short-DLEN read case |
| S4 | OP-TEE: pager in SYSRAM, pageable in secure DDR, ETZPC/TZMA1 (OP-TEE semantics), GIC, CPU1 wake via BKP4/BKP5 + SGI 8, RNG/HASH/CRYP stubs, SCMI server; revisit D5(a) reset-reloaded `Machine.load` | OP-TEE "I/TC: OP-TEE version", "Primary CPU switching to normal world boot"; CPU1 leaves the stub |
| S5 | U-Boot: IDMA into non-secure DDR (`qemu:U458` gate; `qemu:U456` only if it fails), SCMI via OP-TEE, env, extlinux from bootfs | "U-Boot 2026.04-stm32mp-r1", reaches the kernel; `U458` recorded (closed 2026-12-31 from `/tmp/opencode/u481-boot.log`) |
| S6 | Linux to login: D83 USART FIFO (landed in `qemu:U450`), card detect PB7 (`qemu:U455`), remaining devices | kernel log and login prompt on UART4 (reached at ~319 s guest time, U481; gated login-stall assertion test is debt `qemu:U483`) |

**S1-S3 landed results (2026-12-29/30, `qemu:U460`, `U461`, `U463`,
`U469`; `qemu:U468`/`U469` closed).**

- S1 `qemu:U460` (`b15c2fb94f`): generic
  `pyqemu.firmware.MaskRomTarget` (kind `'mask-rom'`) with
  `MaskRomLoader`/`MaskRomHandoff` and the STM32MP15 adapter
  `Stm32Mp15MaskRom` (`MASK_ROM_FORMAT = 'stm32-v1'`); DK2
  `BOOT_CONTEXT` (SD=1, SDMMC1=1; `auth_status=0x7CFDD351` per D74/G2
  and D87 D3), `ROM_TARGET = 'rom'`, `Dk2Board.rom`,
  `boot_handoff(context=)`, stub `build_by_default:
  have_stm32mp1_rom_stub`, `BOOT_PLACEHOLDERS` SD/GPT text, and the
  opt-in script/test `tests/pyqemu/test_stm32mp1_ostl_boot.py`
  (`PYQEMU_OSTL_TEST=1`).  On the pinned image BL2 prints the Model and
  Board banner and `Bootrom authentication succeeded`
  (`test_bl2_model_line`, `/tmp/opencode/u469-testA.out`).
- S2 `qemu:U461` (`e8f003189f`): the generic SoC `i2c` map
  (`I2cDevice`, `i2c_node`) and the DK2 wiring of `stm32-i2c-v2` on
  I2C4 with `stpmic1` at 0x33 (`PMIC_I2C`, `PMIC`, `PMIC_ID`,
  `PMIC_BUS`, `BOARD_I2C`), its one IRQ on EVT SPI 95 behind the
  DECPROT 5 gate; ERR SPI 96 stays unwired (`qemu:U465`) and the pinned
  DTB's EXTI line 24 is noted as the S6 risk `qemu:U466`
  (`machine-definition-schema.md` section 7).
- S3 `qemu:U469` (`0a9ec78be3`, fixing `qemu:U468`): DDRPHYC
  `ZQ0SR0 = 0x8000014A` added to `ready_overrides` as a D74 3(a)
  extension (no signed D74 value changed; decisions note of
  2026-12-30).  Why: pinned BL2 `stm32mp1_ddrphy_init` reads DDRPHYC
  `ZQ0SR0` at `0x5A004188` and requires ZDONE set with ZERR clear.
  Pinned SVD v1.7 facts: `DDRPHYC_ZQ0SR0` offset `0x188`, reset
  `0x14A`, ZCTRL bits 20:0, `ZERR` bit 30, `ZDONE` bit 31.  With the
  reset value BL2 printed `RAM: DDR3-DDR3L 16bits 533000kHz` then
  `PANIC at PC : 0x2ffecb21` in `stm32mp1_ddr_init`
  (`/tmp/opencode/u375-boot1.log`).  The synthetic SVD fixture gained the
  register and tests check the IR reset and the runtime read.

**BL2 milestones now proven on the pinned image** (`/tmp/opencode/u469-testA.out`
and the full log `/tmp/opencode/u469-bootA.log`; both opt-in tests pass):

| milestone | console line / fact |
|---|---|
| PMIC over I2C4 | `INFO:    PMIC version = 0x21` (STPMIC1 `VERSION_SR`) |
| SD boot device | `INFO:    Using SDMMC`, `INFO:      Instance 1`, `INFO:    Boot used partition fsbl1` |
| DDR init passed | `INFO:    Memory size = 0x20000000 (512 MB)` (after `RAM: DDR3-DDR3L 16bits 533000kHz`) |
| FIP loaded, BL32 handoff | `NOTICE:  BL2: Booting BL32` (entry `0x2ffc0000`; fw-config, OP-TEE header/pager/pageable, hw-config and BL33 loaded) |
| OP-TEE early console | `I/TC: Early console on UART#4`, `Pager is enabled. Hashes: 3904 bytes`, `Pager pool size: 76kB`, `Embedded DTB found`, `OP-TEE version: 4.8.0-dev`, `Primary CPU initializing`, `Override the OTP 18: 0 to 0x1e0` |

**Opt-in test timebase (test-only, `qemu:U469`).** The spawned DK2 runs
with `cpus=2`, `icount='shift=0,sleep=off'` and `tcg_thread='single'`
(icount requires single-thread TCG): the guest clock counts
instructions instead of host time.  Reason: BL2's SDMMC FIFO read loop
has a 2 s timeout, and on an ASan+UBSan debug build each MMIO access
costs tens of microseconds of host time (I/O recompile and longjmp), so
under the host clock the FIP read timed out.  This is a test-only
timebase; the product default is unchanged.  The test asserts the
PMIC/SD/DDR/BL32/OP-TEE-early-console lines and limits its PANIC/ERROR
guard to BL2 output before OP-TEE's `I/TC: Early console on UART#4`
(OP-TEE's own output after the handoff is a later stage).

**S4 stop point (`qemu:U470`, diagnosed in `qemu:U472`, D88).**
Original symptom (`qemu:U470`): after `I/TC: WARNING: Embeds insecure
stm32mp_provisioning driver`, OP-TEE hit `Core data-abort at address
0x33806ff0 (Synchronous external abort)` (fsr `0x00000008`, pc
`0x3002440e`, lr `0x30020285`, `cpu #0`) and `Panic 'external abort'`,
then repeated `I/TC: Forced system reset Panic` / `E/TC:0 0 Panic` in a
loop that did not reset the machine.

`qemu:U472` diagnosis (2026-12-30):

- **Abort fixed (fix staged on `qemu/u472`).** The abort at pc
  `0x3002440e` (VA `0x33806ff0`) was a byte read of TZC-400 CID0
  (`0x5C006FF0`) in `io_read8`/`tzc_read_component_id`; the model
  accepted 4-byte accesses only, so the access external-aborted.  The
  fix makes aligned 1/2-byte TZC register reads return the correct byte
  lanes; narrower writes log and return `DECODE_ERROR`;
  `tests/pyqemu/test_tz_gates.py` covers narrow reads and writes.
  After the fix OP-TEE reaches `I/TC: OP-TEE ST profile:
  secure_and_system_services`.
- **TIM15 calibration stop.** OP-TEE then stops in clock calibration:
  `stm32_tim_counter_get_value` polls TIM15 (base `0x44006000`)
  `SR.CC1IF` for 500 ms; TIM15 is an SVD register stub, returns 0
  capture, and `clk-stm32mp1-cal.c:144` panics; under icount CNTPCT
  rose only 2.6M of 12M ticks in 1200 s host.  D88 option A supersedes
  this with an RCC `tim15` kernel clock output (PLL3/APB2DIV/TIMG2PRER
  path, following the `rtc_ck` precedent) and a TIM15 timer peripheral
  with TI1 input capture (CCR1 sampled from the configured timer clock
  and the modelled HSI/CSI oscillators; TISEL HSI 7 / CSI 8).
- **Guest reset not acted on.** `stm32_reset_system` writes
  `RCC_MP_GRSTCSETR = 1` (+0x404); the RCC stores it without acting on
  it and no guest reset-request API existed.  D88 option A adds a
  generic pyqemu guest reset-request path (`PeripheralHandle` reset
  request through a C helper calling
  `qemu_system_reset_request(SHUTDOWN_CAUSE_GUEST_RESET)`, or wiring
  the existing C `gpio-pwr` device), not RCC-specific, and wires the RCC
  write to it; tested that a guest RCC write resets the machine.
- **Open:** the next S4 stop point after D88 is being explored by
  `qemu:U472`; not yet verified here.

**S4/S5 results after D88 and D89, and the D90 GPIOZ diagnosis
(2026-12-30, `qemu:U472` staged on `qemu/u472`, landed as `62eb9f4b7f`,
D89/D90, `qemu:U480` docs; U481 `d1d790a1e5`).** All items below, the
D90 B1 correction included, were staged in worktree `qemu-wt-u472`
(33-file diff, branch `qemu/u472`, rebased on `cfc67c7318`; 24 files
and base `e81da71c56` before B1) and landed as `62eb9f4b7f`;
`qemu:U468`/`U469` are closed, `qemu:U470` is the OP-TEE/GPIOZ finding.

- **TZC-400 narrow reads (fixed, staged).** Aligned 1/2-byte reads of a
  TZC-400 register return the correct byte lanes; narrower writes log
  and return `DECODE_ERROR`; a misaligned halfword read is split into
  two byte reads by the core.
- **D88 TIM15/RCC/TIM implementation (staged).** The RCC exposes
  `hsi_ck`, `csi_ck` and `tim15_k` outputs (PLL3/MCUDIV/APB2DIV/
  TIMG2PRE path, `TIM15EN` gate). The TIM15 Python `Tim` peripheral
  implements TI1 input capture: TISEL 7 selects `hsi_ck`/1024 and 8
  selects `csi_ck`/128 (D89: accepted from the pinned OP-TEE DT/PRESCAL
  evidence, RM0436 not checked caveat), exact rational capture rates
  (3342/6684 -> 64 MHz/4 MHz), DIER reset fallback `0x67E7`.  PSC/ARR
  preload and UEV are not modelled (debt `qemu:U477`).
- **Generic guest reset request (staged).** `PeripheralHandle.request_system_reset()`/
  `system_reset_pending` and `_peripheral_bind(reset_request=...)`
  commit `qemu_system_reset_request(SHUTDOWN_CAUSE_GUEST_RESET)` under
  the BQL, only after a normal read/write callback (not from reset,
  unrealize or a raised callback; timer callbacks are debt
  `qemu:U476`).  The RCC `MPSYSRST` write requests a reset, reads back
  0 and sets `MPSYSRSTF`.
- **Reset-reloaded firmware (staged).** New C helper
  `pyqemu_board_load_data` and `Machine.load_data` (`pyqemu/board.py`,
  `pyqemu/qemu/pyqemu-board.c`); the `rom` `MaskRomTarget` loads only
  inside the construction hook and reloads the ROM stub, FSBL image and
  BootAPIContext at every system reset (D87 D5(b) revised by D89);
  `Loaded` semantics are unchanged.
- **Board inputs and DK2 USER button (staged).** Generic `BoardInputs`
  (`pyqemu/machines/inputs.py`) and DK2 `USER_BUTTON` on GPIOA pin 14,
  active-low, released high (`BOARD_INPUTS`); U-Boot skips download
  mode and autoboots.  A runtime press reaches the pin only at the next
  device callback (debt `qemu:U475`).
- **Boot progress (staged).** U-Boot reaches autoboot (no download
  mode), loads env and extlinux, then Linux 6.18.37.  Linux initializes
  `pinctrl@50002000` (GPIOA..GPIOI banks) and then oopses in
  `stm32_pmx_get_mode` reading GPIOZ+0x20 at VA `0xdea4d020` (external
  abort `0x1008`, "external abort on non-linchfetch"; stack
  `stm32_gpio_get_direction`/`gpiochip_add_data_with_key`/
  `stm32_gpiolib_register_bank`/`stm32_pctl_probe`); GPIOZ base
  `0x54004000`.  Cause: the false ETZPC DECPROT 6 gate (D90).
- **Boot test timebase.** The earlier boot test uses test-only
  `icount='shift=4'` and single-thread TCG and asserts up to U-Boot
  `DRAM: 512 MiB`, no download mode and 0 QMP RESET events.  An
  ASan+icount Linux boot takes tens of minutes, so long Linux
  exploration needs a non-sanitizer build.
- **D90 GPIOZ secure-map correction (implemented, staged 2026-12-30;
  the text below is the work order, the outcome follows it).**
  RM0436 §15.6 Table 94 makes ETZPC DECPROT index 6 **reserved** (not
  GPIOZ); Table 87 lists GPIOZ as TrustZone-aware with pin-level
  security (`GPIOZ_SECCFGR` at `0x54004030`).  The machine's
  `gpioz-gate` came from the OP-TEE header's
  `STM32MP1_ETZPC_GPIOZ_ID=6` and contradicts the manual; the pinned
  OP-TEE `st,decprot` omits id 6, so the non-secure Linux GPIOZ read
  hits the bogus gate and external-aborts.  B1 work order: remove the
  false GPIOZ ETZPC DECPROT 6 / `gpioz-gate` (81 -> 80 gates;
  `RESET_SECURE` without index 6), model GPIOZ as C `stm32mp1-gpio`
  with `SECCFGR` (0x30) per-pin security per RM0436 section 13, update
  `stm32mp15_etzpc.py`/machine `GATED`, tests, and the G11/U380/U383
  signed-map docs and this bring-up note; then continue `qemu:U472` to
  Linux.  A failed ETZPC access is normally a bus error, while a GPIOZ
  security denial fails silently; ST U-Boot `security_init` writes
  `ETZPC_DECPROT0 = GENMASK(25,0)` then `GPIOZ_SECCFGR = 0` and enables
  `RCC_MP_AHB5ENSETR` bit 0.  Rejected: B2 quick unblock (defer
  `SECCFGR`); C open DECPROT 6 (index 6 is reserved in RM0436).
  The 81-gate descriptions elsewhere in this note are historical and
  are corrected to 80 by B1.
- **D90 B1 outcome (landed in `62eb9f4b7f`).** `stm32mp15_etzpc.DECPROT`
  has 80 indices (6 reserved, provenance RM0436 Table 94), 12
  `RESET_SECURE`; DK2 74 gates + 6 RAM ports (synthetic SVD 13 + 6).
  `stm32mp1-gpio` gained `secure-pins` and `seccfgr-reset`
  (`hw/gpio/stm32l4x5_gpio.c`, RM0436 13.3.16/Table 83/13.4.12):
  SECCFGR at 0x30 (reset `seccfgr-reset & secure-pins`), read by both
  worlds, written by secure accesses only (non-secure write discarded,
  `LOG_GUEST_ERROR`); MODER..BRR bits of a secure pin RAZ/WI for
  non-secure or unspecified attributes, never a bus error; migration
  subsection `stm32l4x5-gpio/seccfgr` only when `secure-pins` != 0.
  `soc_ir` makes every `GPIO_SECURE_PORTS` block with a `SECCFGR`
  (pinned SVD GPIOZ) the C GPIO, `secure-pins` from its `SEC<n>` fields
  (0xFF) and `seccfgr-reset` from the SVD reset (0xFF); strict builds
  reject a GPIOZ block without `SECCFGR`.  The direct-boot variant sets
  GPIOZ `seccfgr-reset` 0 (`DIRECT_GPIOZ_SECCFGR`) and its DECPROT0
  reset becomes `0x03FFCFFF`.  Boot (non-sanitizer
  `qemu-wt-u472-build-fast`, `icount shift=4`): Linux 6.18.37 adds the
  GPIOZ bank (`pinctrl@54004000`) at ~30 s guest time, runs `/init` at
  ~99 s, mounts the rootfs and starts systemd-udevd, then from ~161 s
  repeated `rcu_preempt detected stalls` on CPU1 ("timer wakeup didn't
  happen", "possible timer handling issue on cpu=1"); no login in 270 s
  host wait.  Other probe failures on the way (vrefbuf/ADC, USB PHY,
  ETH MDIO, IWDG IRQ trigger, DSI, Bluetooth) are modelling gaps, not
  stops.  After U481 (`d1d790a1e5`, LPTIM4 broadcast clockevent model):
  the same opt-in full-chain boot reaches the serial login prompt
  (`stm32mp1unknown login: root (automatic login)`) at ~319 s guest
  time with 0 `rcu_preempt` stall lines (was 23), log
  `/tmp/opencode/u481-boot.log`.
- **U458 gate closed (2026-12-31).** `qemu:U458` is closed satisfied
  from `/tmp/opencode/u481-boot.log`: U-Boot IDMA (`boot.scr.uimg`
  4237 bytes read, uImage 9744896 B to DDR `0xc2000040`, "Verifying
  Checksum ... OK"; env saves "Writing to MMC(0)... OK") and Linux
  `mmci-pl18x` mmc0 IDMA (ext4 r/w, resize2fs, p8/p9/p11 mounts) reach
  DDR through TF-A's TZC with unspecified attributes (non-secure
  NSAID 0), with no `IDMATE`/`DECERR`/TZC failure.  `qemu:U456` is not
  triggered; it stays open only for the residual TZMA1
  secure-vs-unspecified gap and NSAID != 0 masters.  `qemu:U472`
  landed as `62eb9f4b7f` and U481 as `d1d790a1e5`; `qemu:U375` closes
  once `qemu:U474` lands.
- **Store state.** `qemu:U472`/`U481` are landed; open debts
  `qemu:U475` (runtime button press), `qemu:U476` (timer callbacks
  reset request), `qemu:U477` (TIM PSC/ARR preload/UEV), `qemu:U482`
  (LPTIM fidelity), `qemu:U483` (gated login assertion test) and
  `qemu:U457` (UART/FDCAN clocks); `qemu:U480` was the D89/D90 docs
  pass and `qemu:U474` is this docs pass.

Related open nodes: `qemu:U467` (BL2 prints
`CPU: STM32MP157CAC Rev.?` / "Cannot get CPU version" / "debug
disabled": BSEC OTP/debug profile mismatch, BL2 continues),
`qemu:U464` (optional ECDSA verify), `qemu:U465` (I2C4 ERR SPI 96),
`qemu:U466` (EXTI line 24 / runtime GIC delivery); `qemu:U406`
deferred.  `qemu:W67` remains in_work for S4+; this S4 docs pass is
`qemu:U473` (`qemu:U471` was the S1-S3 pass).

## 5. DTS importer and cached prebuilt DTB (D63)

### 5.1 What exists today (R; updated 2026-12-24, E5 W2(b))

- `cpp` + `dtc -@` + hash cache keyed by inputs, flags and tool
  identity: `pyqemu/catalogue.py:89-107`, `:918-1000`
  (`DtbArtifact` at `:558`).
- Stub-tested: `tests/pyqemu/test_catalogue.py:9-12`, `:547-586`.
- `AliasEntry` and mappers: `pyqemu/ir.py:755-808`.
- **Landed (U352, D63 Option A and D73; review fixes applied):
  `pyqemu/dts.py`.** Stdlib FDT reader `read_fdt(data) -> FdtTree`
  (v16/v17 header, big-endian structure/strings/memreserve blocks,
  bounds, token, string, phandle (0/0xffffffff rejected),
  duplicate-sibling and nesting-depth (cap 64, `MAX_FDT_DEPTH`)
  validation; malformed/truncated/too-deep input raises
  `DtsCompileError`; exposes paths, raw properties and typed helpers,
  phandles, `/memreserve/` entries and `/__symbols__` labels).  Importer
  `import_dtb(DtbArtifact, aliases, ...) -> DtsImport(machine (partial
  MachineIR), dtb, node_map, diagnostics, regs, interrupts)` consumes
  the cached `DtbArtifact` bytes/provenance without re-reading the DTS
  and keeps the compiled DTB first-class for direct boot.
- What the importer builds: `/cpus` (`role="cpu"`), root `memory` and
  `reserved-memory` children plus `/memreserve/` (higher-priority RAM
  overlays; reserved/memreserve entries whose base is not 4 KiB-aligned
  are skipped with `DTS-RESERVED-UNALIGNED`, any positive size is kept
  since U411), `reg` translation through
  `#address-cells`/`#size-cells` and ancestor `ranges` (zero-cell ranges
  rejected; address-only bus child `reg` such as I2C/SPI/MDIO is
  ignored with `DTS-REG-ADDRESS-ONLY`), device nodes (compatible, alias
  `impl`/props/hooks), alias `MMIOMapper`/`IRQMapper`/`ClockMapper`
  application (`IRQMapper` also declares the matching `IRQOutput`),
  GICv2-family 3-cell SPI/PPI decoding (decoded in
  `DtsImport.interrupts`; SPI target line = SPI index, PPI partial line
  `1024 + number` with CPU mask; disabled or disabled-ancestor interrupt
  controllers skipped with `DTS-IRQ-CONTROLLER-DISABLED`; GICv3/generic
  `arm,gic` rejected), fixed-clock `ClockNode`s and device clock
  phandles (`clock-output-names`, `clocks`/`clock-names`; a disabled or
  disabled-ancestor provider still has `#clock-cells` validated and its
  argument cells consumed, then is skipped with `DTS-CLOCK-DISABLED`;
  CPU `clocks` ignored with `DTS-CPU-CLOCK`),
  `status`/`secure-status` filtering (disabled skipped, secure-only kept
  with `DTS-SECURE-ONLY` because no secure view yet), and `/chosen` into
  `BootSpec(mode="direct")`/`DirectBoot` only when `boot_kernel` is
  passed (`bootargs` -> `cmdline`, `SourceRef` of the base DTS id;
  otherwise `DTS-BOOT-KERNEL-MISSING` and `machine.boot` stays None;
  `/psci` method `smc`/`hvc`/`disabled` copied when enabled, unknown
  method warns `DTS-PSCI-METHOD`).
- SVD cross-check expectation builder (U354):
  `pyqemu.svd.expectations_from_dts(DtsImport)` derives
  `PeripheralExpectation`s from the imported devices' alias-applied
  `MMIOMapping` (lowest sysbus region, else first decoded DTS `reg`)
  and `IRQExpectation`s from the decoded interrupts (binding/SVD
  `number`, decoded controller id); a container-relative `MMIOMapping`
  raises `ValueError` (its base is not absolute before construct/
  override memory resolution).  `tests/pyqemu/test_dts.py` uses it
  instead of a test-local builder; construct/board wiring with the
  board `svd_only` flag and SVD-side controller id remains W4/W5.
- Residuals closed (U355): the importer no longer keeps a duplicate
  `_alias_table`; `pyqemu.ir._alias_table` is shared with
  `pyqemu.construct.resolve_aliases` from the neutral pure-Python IR
  module, so `pyqemu/dts.py` stays stdlib/IR-only and independent of
  the construct layer.
- Tests: new `pyqemu-dts` (`tests/pyqemu/test_dts.py`, 38 tests: 37 pass
  plus the system-dtc compile case skipped when `dtc`/`cpp` are absent)
  with a stdlib synthetic DTB writer, depth (including exact cap)/
  duplicate/zero-cell/phandle/suffix-shared-nameoff regressions,
  disabled provider/ancestor and bus-child cases, CPU-clocks case,
  4096-alignment cases, `validate_machine` regression, bare numeric/
  string alias props and mapper cases, GICv3/generic rejection, SVD
  cross-check cases against `pyqemu/svd.py:cross_check` through
  `expectations_from_dts` (including alias-mapped `dts:reg[1]` region
  selection, lowest-region selection, IRQ controller handling and
  container-relative mapping refusal), stub-tool cached `compile_dtb`
  reuse, and a system-`dtc` case (meson
  `find_program('dtc', required: false)`, D73; no subproject option
  added).
- `pyqemu/construct.py:resolve_aliases` is unchanged: the importer
  applies alias mappers at import time; construction still warns
  `ALIAS-MAPPER-UNUSED` for a hand-written IR device that has mappers
  left to apply (`pyqemu/construct.py:358-415`).

### 5.2 What remains partial / missing (E5 W2(b) residuals)

- The importer output is deliberately partial: `impl` without a
  matching alias, `qom_type`, register maps/blocks, buses, DMA
  references and views/secure-world assignment still come from SVD,
  aliases or L3 overrides.  `no-map` reserved regions and initrd address
  properties have no IR representation and warn.
- Bus `bus_address` residual (open, W5): an address-only child `reg`
  under a parent with `#size-cells = 0` (I2C/SPI/MDIO) is validated
  then ignored with `DTS-REG-ADDRESS-ONLY`; it is not stored in
  `DeviceNode.bus_address`.  The D43 lowering exists in construct, but
  the partial IR builds no bus nodes/bus ids.  The STM32MP1 I2C v2
  controller and STPMIC1 slave landed as C qdev with a qtest
  (`5d0db15dd0`, U372); decoding the DTS bus address and wiring I2C4 on
  the machine is W5.
- `secure-status` per-view split residual (open, W5): secure-only nodes
  (`status="disabled"`, `secure-status="okay"`) stay enabled in the
  partial IR with `DTS-SECURE-ONLY`; no per-view split is applied.
  `DeviceNode` has no view field (views are only referenced through
  memory/MMIO `container=` and links).  Generic views landed in W1 and
  the STM32MP1 secure placement is landed in the machine IR through
  `secure_overrides` (G11 narrowed, `7a59d81080`, U380), not through
  DTS `secure-status`; applying secure-status per view from an imported
  DTB is still open.
- Interrupt decoding is limited to GICv2-family 3-cell controllers
  (SPI/PPI; SGI, GICv3/GICv2M, other controllers and
  interrupts-extended raise `DtsCompileError`).  PPI uses the
  GICv2-specific documented partial-IR line encoding (`1024 + number`)
  with the CPU mask preserved in `DecodedInterrupt.cpu_mask` (both in
  `DtsImport.interrupts`); lowering those partial lines to QEMU per-CPU
  GPIO lines is residual W5 work.  `DecodedInterrupt.number` is the
  binding/SVD space (SPI index, e.g. STM32MP1 USART1 = 37) while
  `irq_id` is the architectural GIC id.
- `/aliases` node residual (W5): the node is skipped by design and not
  applied.  It is a guest path-name table (e.g.
  `serial0 = "/soc/serial@10000"`), not hardware topology; it does not
  set IR ids (which still come from `/__symbols__` labels or sanitized
  node names) and the compiled `DtsImport.dtb` retains it for direct
  boot.  Using aliases in boot/DTB fixups, if a consumer ever needs
  them, is W5.
- `chosen` maps to `DirectBoot` only when `boot_kernel` is provided;
  otherwise `machine.boot` stays None and `DTS-BOOT-KERNEL-MISSING`
  warns for L3/overrides (W5).  The kernel/initrd host paths are not in
  DT.
- `resolve_aliases` in `pyqemu/construct.py` still does not apply
  mappers for hand-written IR; its runtime `ALIAS-MAPPER-UNUSED`
  diagnostic text at `pyqemu/construct.py:481` still says no DTS
  importer (the U353 docstring fixes landed at base `a2c47b1fb1`;
  tracked as follow-up `qemu:U365`).
  The SVD cross-check expectation builder is
  `pyqemu.svd.expectations_from_dts` (U354; a container-relative
  `MMIOMapping` raises `ValueError` because its base is not absolute
  until construct/override memory resolution), but `construct.prepare`
  has no DTS integration yet, so calling `svd.cross_check` with the
  imported expectations, the board `svd_only` flag and the SVD-side
  controller id remains open (W5).
  The `_alias_table` duplication is closed (U355, 5.1): both import and
  `resolve_aliases` call `pyqemu.ir._alias_table`.
- SVD source (D76, 2026-12-24): the official ST zip with its hash is
  now the chosen source; the user downloaded it, and the zip/internal
  SVD hashes are recorded in section 6.3 (G10).
- W4/W5 tasks are tracked in the todo-mcp store; W4 landed (commits in
  section 8) and the open follow-ups (`qemu:U381`, `U384`, `U385`,
  `U390`, `U394`) are listed in section 8 and section 9 (`U395`,
  the RAM IOMMU ports, is implemented: section 6.2 and 6.7);
  the 2026-12-28 wave closed `U378`, `U379`, `U382`, `U388` and `U396`.
  The review outcomes are in section 9.

### 5.3 dtc provisioning

The report ran `which dtc` and found none installed. Options: a system
`dtc`, or a gated option that builds `subprojects/dtc` with
`tools=true`. Its `meson_options.txt:1` defaults `tools` to true, but
QEMU forces `tools=false` (`meson.build:2073`). Precedent:
`pc-bios/dtb/meson.build:10-24`. D73, under D63/D19.

### 5.4 Proposed importer API and tests

- `pyqemu/dts.py` with `read_fdt(bytes)->FdtTree` and
  `import_dtb(DtbArtifact, aliases)->DtsImport(machine (partial
  MachineIR), dtb, node_map, diagnostics)`. The cached DTB is reused
  for direct boot. Stdlib only; no pylibfdt.
- Tests: a synthetic DTB, plus mapper and cross-check cases against
  `pyqemu/svd.py:504`.

### 5.5 IR gaps this importer exposes

views/`secure-status` per-view split (W4), links, CPU-sourced IRQs, PPI
per-CPU lines (W5), clock index cells, `chosen`/`/aliases` boot use
(W5), bus/`bus_address` placement (W4), DMA references.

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

- RCC, PWR, TAMP, STGEN, SYSCFG, DBGMCU, RSTSCLRR, DDRCTRL/PHY:
  RCC is a Python peripheral (`pyqemu.machines.stm32mp1.Rcc`; user
  decision 2026-12-25, G7/D74 amendment) because register hooks cannot
  link two registers (set/clear pairs and enable/ready pairs share one
  state).  `Rcc` also drives the `rtc_ck` clock output (`qemu:U393`,
  `90541e25be`): `RCC_BDCR` RTCSRC/RTCCKEN/VSWRST, `RCC_RTCDIVR`
  RTCDIV and the LSE/LSI/HSE oscillator bits, whole Hz, with `RCC_BDCR`
  kept over a system reset and `VSWRST`/`backup_reset` resetting it and
  the RTC/TAMP domain.  `RTCSRC` is write-once until a VSW domain reset
  (the model's `RCC_WRITE_ONCE` semantic rule; the SVD's read-only mark
  is not overridden).  The others are `svd_stub` with hooks (regblock)
  and the D74 ready values (`DDRCTRL` STAT=1, DBGCAM=`0x36000000`,
  SWSTAT=1, `DDRPHYC` PGSR.IDONE=1 and, added by `qemu:U469` as a D74
  3(a) extension, `DDRPHYC` ZQ0SR0=`0x8000014A` with ZDONE set and ZERR
  clear; PWR OR). Unlisted peripherals
  return SVD reset values (Renode ApplySVD-style; confirmed
  2026-12-24).  The TZC-400 is the real `tzc400` C device wired in the
  machine (below); the old `svd_stub` `TZC_GATE_KEEPER` placeholder is
  gone.
- ETZPC and TZC-400: landed as C devices in `hw/misc/tzc400.c` and
  `hw/misc/stm32mp1_etzpc.c` (`21fa7f1ebd`, U371+U361; D65/G6), tested
  by `tests/pyqemu/test_tz_gates.py`. TZC-400 has two filters, nine
  regions, NSAID checks, a DECERR bus error response, violation IRQ and
  FAIL_* records; its registers are secure-only and the gate keeper is
  closed at reset (DECERR until firmware opens it).  Narrow-access fix
  (staged by `qemu:U472`, 2026-12-30): aligned 1/2-byte register reads
  return the correct byte lanes (OP-TEE's `io_read8` of CID0 at
  `0x5C006FF0`), and narrower writes log and return `DECODE_ERROR`;
  `tests/pyqemu/test_tz_gates.py` covers narrow reads and writes.  The
  machine wires the real `tzc400` in front of the DDR window (`qemu:U380`,
  `7a59d81080`; D74): registers at `TZC_BASE`, filter 0 mapped at
  `DDR_BASE` over the whole 1 GiB window, `tzcint` on GIC SPI 4 (the
  DK2 runtime test checks GICD_ISPENDR1 bit 4), filter 1 stays unmapped
  (`qemu:U405` a2, user decision 2026-12-28: the machine is
  filter-0-only, the CPU path, until a non-CPU DDR master is modelled,
  deferred node `qemu:U420`), and DDR answers DECERR until secure
  firmware opens the gate keeper.  Earlier direct-boot programming plan
  (history, `qemu:U405` b2): generic D69 direct-boot lowering is
  `qemu:U416` and DK2 TZC/RCC programming was `qemu:U417` (blocked by
  U416).  Signed D78 (2026-12-29, user, option 5 with defaults) instead
  uses a direct-boot machine variant where DDR is plain RAM at
  `0xC0000000` in system memory (no TZC firewall; the normal machine
  keeps the TZC), the ETZPC/peripheral security is pre-opened for
  non-secure Linux as a hardcoded direct-boot profile (the
  ROM/secure-only permanence stays), and RCC/clocks and `RCC_BDCR`
  (LSEON+RTCCKEN+RTCSRC=LSE, `0x00110021`) are pre-configured in the
  machine definition construction path; generic D69 direct-boot
  lowering stays unchanged (largest system RAM) and `qemu:U417`
  implements the variant, profile and tests.  The filter-1 note above
  (`qemu:U405` a2, deferred `qemu:U420`) remains history for the normal
  machine.  ETZPC implements
  DECPROT, locks, TZMA0/TZMA1 and the
  three named GPIO deny lists (indices 0..95, three lists: deny-secure,
  deny-nonsecure-read, deny-nonsecure-write).  U380 added the TZMA0/TZMA1
  IOMMU filter ports to the device (`hw/misc/stm32mp1_etzpc.c`,
  `include/hw/misc/stm32mp1_etzpc.h`:
  sysbus regions 1/2 with downstream links and size properties, 4 KiB
  granule, a TZMA write/reset that changes the secure size unmaps
  cached translations, locks freeze R0SIZE): the region from offset 0 to
  `R0SIZE * 4 KiB` is secure (non-secure access `MEMTX_ERROR`), the
  rest open, R0SIZE 0 all non-secure and reset 0x3FF all secure.  The
  machine maps TZMA1 at the SYSRAM address (`0x2FFC0000`); TZMA0 (ROM)
  is unmapped.  R0SIZE counts 4 KiB pages as OP-TEE reads it; TF-A
  sp_min writes secure pages minus one, so a TF-A-configured SYSRAM has
  one secure page less here: a W5 risk carried into the W5 firmware run
  (`qemu:U375`) to verify against the pinned ST OpenSTLinux TF-A
  sp_min, with no model change now (`qemu:U406` a, user decision
  2026-12-28).  Stage 0 (`qemu:U459`, section 4.5) shows the pinned
  chain is OP-TEE (no sp_min image), so the risk is not exercised and
  `qemu:U406` is deferred per D87/D10.
  Unspecified attributes count as secure on the TZMA ports only
  (loaders and SDMMC DMA), a documented D72 exception in
  `include/hw/misc/stm32mp1_etzpc.h`; the ETZPC registers, the gates and the
  TZC-400 treat unspecified as non-secure.  DECPROT `0b01` is expressed
  with per-direction deny inputs on `pyqemu-attrs-gate` (U376, user
  decision 2026-12-25): `deny-secure` to unnamed input 0,
  `deny-nonsecure-read`/`deny-nonsecure-write` to the same-named
  inputs, so `0b01` passes NS reads and refuses NS writes.  U361 reset
  re-drive: the ETZPC reset exit phase drives all three deny lists to
  the level of the reset configuration, so a gate that clears its
  inputs on reset (tz_ppc_reset precedent) is blocked again after a
  system reset.  `pyqemu/machines/stm32mp15_etzpc.py` is the public
  DECPROT table (80 assigned indices, RM0436 Table 94, checked against
  the OP-TEE/TF-A headers, no private names; 81 before D90 took the
  OP-TEE header's GPIOZ id 6, which RM0436 reserves) with
  `RESET_SECURE` (the 12 indices secure at reset, 13 before D90),
  `SVD_GROUP` (`:98`) and `svd_names` (`:140`) for the peripherals the
  ST SVD splits into several blocks: TT_FDCAN (FDCAN1/FDCAN2), ADC
  (ADC/ADC2/ADC_common) and ETH (ETH_MAC_MMC/ETH_MTL/ETH_DMA).
  `qemu:U383` (`bbfbd607b0`) gates all assigned DECPROT indices (81
  then, 80 since D90; 71 one-block devices now):
  `GATED` (`pyqemu/machines/stm32mp157.py`, re-exported by the DK2
  file) covers 6 memory nodes, 71 one-block devices (72 before D90)
  and the 3 SVD groups; `GATE_MEMBERS`
  (`:309`) lists the device blocks behind each gate; one
  `pyqemu-attrs-gate` per DECPROT index sits over the 4 KiB pages of
  its memory node or devices, with one shared gate window for each
  multi-block group (TT_FDCAN `0x4400e000`+`0x6000` including the CCU
  and the FDCAN message RAM, U402,
  ADC `0x48003000`+`0x1000`, ETH `0x5800a000`+`0x2000`); `_stub_size`
  (`:551`) gives a moved `svd_stub` its block size; `secure_overrides`
  (`:583`) fails closed for the pinned ST SVD: machine_ir defaults
  `strict_gates=True` and a GATED target the machine lacks raises
  `SchemaError`, while synthetic/subset SVDs pass `strict_gates=False`
  explicitly and skip absent targets; a present member without exactly
  one MMIO mapping is always `SchemaError` (U396, `690016b215`).  The
  synthetic test SVD builds 19 firewalls (TT_FDCAN over the message RAM
  alone, U402; 13 gates and 6 RAM ports), the ST SVD 80 (74 gates and 6
  ports); 20 and 81 before D90 removed the false GPIOZ index 6.
  TAMP and BSEC have no DECPROT index and keep their own register
  security (U373 user decision).  The TT_FDCAN CCU is in the pinned SVD
  at 0x44010000 and joins the TT_FDCAN gate window.  The FDCAN message
  RAM, absent from the ST SVD, is modelled and gated by `qemu:U402`
  (user decision 2026-12-28, choice B): one `ram` node `fdcan_mram`
  `0x44011000`+`0x2800` in `MEMORY`, moved by `GATE_MEMORY` into the
  `tt_fdcan-bus` view at offset `0x3000` behind the DECPROT 62 gate,
  whose window becomes `0x4400e000`+`0x6000`; `0x44013800`..`0x44013fff`
  is page-rounding padding (decode error).  Source: the pinned catalogue
  DTB member `stm32mp157c-dk2.dtb` (`can@4400e000` reg
  `<0x44011000 0x1400>`, `bosch,mram-cfg` offset 0x0; `can@4400f000`
  reg `<0x44011000 0x2800>`, offset 0x1400): one shared RAM, CAN1 slice
  `0x44011000..0x440123ff`, CAN2 `0x44012400..0x440137ff`.  Correction
  (U423/U429): the `bosch,mram-cfg` offsets are software element offsets
  the Linux `m_can` driver writes into SIDFC/RXFnC/TXBC; both controllers
  link the whole shared RAM with `mram-offset` 0.  The
  non-page-multiple size relies on `qemu:U411` (`70c0e82272`, RAM/ROM
  need a 4 KiB aligned base only).  It is gated over any SVD: a subset
  SVD keeps the TT_FDCAN gate over the RAM alone.  The FDCAN controllers
  landed 2026-12-28 (`qemu:U423`/`U425`, D77; `d4ededd02e`,
  `64432707fd`): FDCAN1 and FDCAN2 are C `stm32mp1-fdcan` (Bosch M_CAN
  3.2.1) qom devices in place of their `svd_stub` blocks, each a 0x400
  window at the SVD base (`0x4400E000`, `0x4400F000`), IRQ outputs
  `it0`/`it1` on GIC SPIs 19/21 (FDCAN1) and 20/22 (FDCAN2), the TTCAN
  register stub on FDCAN1 only, both linking the whole shared
  `fdcan_mram` behind the TT_FDCAN gate with `mram-offset` 0, and
  `kclk` wired to a fixed 24 MHz HSE source clock (the RCC_FDCANCKSELR
  reset; it does not follow later FDCANSRC writes yet).  They are
  unconnected by default (O10; `can={...}` of `prepare_machine`/`build`
  wires them).  The earlier plan (`qemu:U409`, `qemu:U418`) was an
  FDCAN behaviour peripheral model plus a Linux SocketCAN host bridge
  (classical and FD frames, vcan/native/SLCAN), similar in spirit to
  Renode's host-integration/can.html, needed for the GD32 machine;
  Renode's `STM32_FDCAN.cs`, `MCAN.cs`, `MCAN_Structures.cs`,
  `STMCAN.cs` and `SocketCANBridge.cs` are behaviour references only
  (MIT, no code copied; G14 wording unchanged), the pyqemu API differs
  from Renode, and design analysis is `qemu:U418` (heavy explorer; user
  decision 2026-12-28, D62 note; design note
  [`pyqemu-can.md`](pyqemu-can.md), signed decision D77).  Stage A
  shipped (`can-host-socketcan` hardening `077b86a1aa`, `9f285b5d9f`;
  pyqemu CAN API `c67541b6fb`), stage B shipped 2026-12-29
  (`can-host-pyqemu-link` `9894203733`, CAN segments and SocketCAN
  bridge `d732b382d9`, end-to-end test `26949a5e5a`), and the migration
  blocker `qemu:U431` shipped (`3bbda25ffc`, D77 O6: model migratable,
  host/link blocks migration).  Remaining follow-ups: `qemu:U430`
  (NBTP/TEST/TTCAN lows) and the stage B follow-ups `qemu:U434` (U431
  lows), `qemu:U435` (session engine duplication) and `qemu:U436`
  (export classes from `pyqemu.link`).  Tests:
  `tests/pyqemu/test_stm32mp157c_secure.py` (IR, built machine and
  guest tests, DECPROT open/locks including USART2 index 30 closing on
  `0b00` and reopening `0b01`/`0b10`/`0b11`, DECPROT1..5 cleared closing
  every index, reset restoring and re-driving, TZMA1 guest TLB
  invalidation red without invalidate, reset state).
  RAM DECPROT targets (`qemu:U395`, user choice B of 2026-12-28): the
  six memories with a DECPROT index of their own (`PORT_MEMORY`:
  BKPSRAM 1, SRAM1..4 80..83, RETRAM 84) sit behind a
  `pyqemu-attrs-iommu` port `<id>-port` each (`PORT_TYPE`; fork-local
  `pyqemu/qemu/pyqemu-attrs-iommu.c`, the IOMMU form of
  `pyqemu-attrs-gate` with its inputs, reset and wiring), in front of
  the same `<id>-bus` view, driven by the same three ETZPC deny lines.
  Translate (the ETZPC TZMA/tz-mpc pattern): 4 KiB granule, IOMMU index
  0 secure / 1 non-secure, a world allowed both directions goes to the
  RAM itself (TCG fast path: code runs from it, `address_space_write_
  rom()` writes it, DMA maps it), any other world to a filter region that decides each
  access (bus error, or forward: DECPROT `0b01` non-secure reads and
  fetches run through MMIO, since the TCG IOTLB translates without a
  direction); every input level change, the reset and a migration load
  unmap both indices.  Unspecified attributes are non-secure on these
  ports (D72 rule, as the gates; the "unspecified is secure" exception
  stays TZMA-only) once the reset is over: an attribute-less write or
  DMA reaches a port RAM only while its DECPROT lets the non-secure
  world write.  Reset window: during the system reset's hold phase, between the ports' clearing
  of their deny levels and the ETZPC's re-drive in its exit phase, the
  ports are open: the ROM blobs written by `rom_reset()` (registered
  after the sysbus tree, so it runs after the ports' hold; the images of
  `-device loader,file=`, ELF or raw) reach all six RAMs at every reset,
  BKPSRAM at `0b00` included, as the old MMIO gate did not
  (`test_reset_loaders`).  The `-device loader,data=` write (a reset
  handler registered at the loader's realize, before the sysbus tree)
  runs before the ports' hold phase and sees their levels of before the
  reset (all low at the first reset).
  Reset order (system reset: all enter, then all hold, then all exit
  phases): ETZPC enter restores DECPROT; the sysbus hold phases (the
  ports clear their levels), then the later legacy handlers
  (`rom_reset()`); ETZPC exit re-drives every line.  `fdcan_mram` stays a RAM behind the TT_FDCAN MMIO
  gate (it shares that index with the FDCAN register blocks):
  follow-up if its fast path or DMA ever matters.  Tests:
  `test_stm32mp157c_secure.py` (`check_ram_ports`: SRAM1 and BKPSRAM
  under all four DECPROT values in both worlds, unspecified reads and
  writes after reset, a DECPROT lock on SRAM1; `test_reset_loaders`:
  real `-device loader` ELF and `data=` writes at the first and later
  resets; `test_ram_port_guest`: a guest executes from a port RAM
  through secure and NS=1 mappings under each value, prefetch/data
  aborts where refused; with the port's unmap disabled by hand it
  fails, checked twice on 2026-12-28, the source restored) and
  `test_tz_gates.py` (`test_iommu_directions`, `test_iommu_realize`,
  the port in `test_gate_migration`).
- SDMMC2 C qdev: landed in `hw/sd/stm32-sdmmc.c` (`d1ce0b51f4`, U370):
  FIFO, IDMA single-buffer and LLI (ULA/ULS/ABR), DTEN/CMDTRANS Linux
  `mmci-stm32` flow, 32-bit register accesses only, an optional
  `dma-memory` link for the IDMA AddressSpace, `STA`/`ICR`/`MASK`
  semantics with ICR clearing flags; `tests/qtest/stm32-sdmmc-test.c`.
  Machine wiring is W5; in the landed W5 work the DK2 microSD is SDMMC1
  (D84; wired by `qemu:U444`/`U446`), while SDMMC2 is the Wi-Fi SDIO
  and stays an SVD stub (D84).  SPI v2, DMA/MDMA remain future C
  qdev (hot path). C devices go in upstreamable `hw/`, not fork-local
  `pyqemu/qemu/` (G5).
- ETH1 C qdev (D92, `qemu:U491` A1, landed `e47d41e3eb`):
  `hw/net/dwc_eqos.c` is the DWC EQoS 4.x core
  (abstract `dwc-eqos`).  `hw/net/stm32mp1_eth.c` is the `stm32mp1-eth`
  subtype, with MACVR 0x4042, HWF1/HWF2 from the SVD, model HWF0
  0x000c0027 (no COE/TSSEL, D92 Q4), 2 TX / 1 RX channels and a
  0x2000 window.  `hw/net/rtl8211f_phy.c` is the embedded RTL8211F PHY
  (`phy-addr`, default 0).  The device has an `hclk` clock input, a
  `dma-memory` link, sysbus IRQ 0 and the NIC properties.  Tests:
  `hw/arm/stm32mp1-eth-test.c` and `tests/qtest/stm32-eth-test.c`
  (`-nic socket,fd=` socketpair).  DK2 wiring (`qemu:U492` A2): the
  three ETH SVD stubs are one `stm32mp1-eth` node `eth` (`eth_node`,
  0x5800A000+0x2000 behind the unchanged DECPROT 94 gate, GIC SPI 61,
  `dma-memory` the nonsecure view, `hclk` fixed 266.5 MHz), the board
  MAC (`ETH_MAC` 52:54:00:d2:00:01 by default) in BSEC OTP 57-58 and the
  NIC `mac`, and the N3 netdev API (`Machine.add_netdev`, `NetdevSpec`,
  DK2 `build(eth=...)`).  SYSCFG PMCSETR stays a stub; ETH1_WKUP (62,
  via EXTI) and ETH1_LPI (142) are unwired.  Details are in
  `stm32mp1-ethernet.md` sections 8-9.  A3 (`qemu:U493`): the EXTI
  stub's `EXTI_HWCFGR4` reset is 0x212 (event 70 direct; inferred
  from Linux v5.10, unconfirmed on silicon, `qemu:U503`), so Linux's
  stmmac open gets its WoL IRQ; the opt-in network stage
  (`PYQEMU_OSTL_TEST=1 PYQEMU_ETH_TEST=mock`) pings the mock peer from
  U-Boot and from Linux `end0` (ARP/ICMP/UDP) under `-icount
  shift=4,sleep=off`.  The full chain hangs intermittently in the
  first-boot online rootfs resize (~153 s guest; 6 of 7 boots in U493,
  also without a netdev but always with the U491 `eth` device; CPU1 in
  OP-TEE PSCI standby, CPU0 with IRQs masked; not shown pre-existing -
  a pre-U491 baseline rerun is needed) - debt `qemu:U502`; the
  network stage boots from the U-Boot prompt without the resize
  initrd.  Early RCU stalls (U481 class) were seen in 2 of 9 boots
  under both time bases.  `stm32mp1-ethernet.md` section 10.
- eMMC (D74, G3; user decision 2026-12-25, U369): per-partition raw
  `file(+offset)` backing landed in `hw/sd/sd.c` (`f15cf84a18`),
  documented in `docs/system/devices/emmc.rst`: boot1, boot2, user,
  RPMB and GPP1..4 each backed by raw file + offset (and size).
  Reads past EOF and filesystem-reported holes return 0xFF; writes
  pre-fill unwritten portions of touched host pages with 0xFF
  (host-page read-modify-write at `qemu_real_host_page_size`), stay
  sparse and never preallocate to the 4 GiB logical size. Caveat:
  untouched regions between written host blocks rely on the host block
  layer reporting holes; filesystems without reliable hole reporting,
  and pre-existing sparse images with allocated zero regions, can read
  as zero. A present partition with no backing file uses a temporary
  volatile in-memory backing and warns, with a migration blocker while
  in use; tests/qtest/emmc-partition-test.c. No machine wiring yet.
- Python ports landed (`pyqemu/machines/stm32mp1_peripherals.py`,
  `3a13c1ea19`, U373; G9; D62, D71, D74): BSEC, HSEM, RNG, RTC, IPCC and
  TAMP replace their `svd_stub` blocks.  BSEC models the DK2 OTP profile,
  sticky locks (W1S, no keys), and OTP-SECURED access rules with APB
  SLVERR; HSEM is one owner plus the D71 synchronous proxy (HSEM_IT1 at
  GIC SPI 125, `mcu` link port template with requester_id); IPCC has 6
  channels per direction and SPIs 103/104; RNG1/2 read host entropy
  (`os.urandom`, injectable source; SPIs 133/134; D5 record/replay note:
  not deterministic across runs); RTC has SMCR TrustZone filtering
  (SPIs 198/199), backup-domain reset and a calendar on
  `QEMU_CLOCK_VIRTUAL`; TAMP has BKP zones, TAMPDPROT polarity, external
  tamper inputs and reset re-drive (SPIs 2/197).  TAMP/RTC security
  follows the hardware (RM0436, same IP in RM0441/RM0442; user decision
  2026-12-25): open at backup-domain reset except SMCR writes, firmware
  closes them via SMCR; BSEC OTP-SECURED denies with SLVERR.  The
  `PeripheralHandle.vtime_ns` path (`_peripheral_bind(vclock=)`, U373)
  supplies QEMU_CLOCK_VIRTUAL to callbacks under the BQL.
- Peripheral timer and clock facilities, landed for the RTC:
  `PeripheralHandle` has one one-shot `QEMU_CLOCK_VIRTUAL` timer per
  peripheral committed after the next callback like IRQ levels (U386,
  `158ce870b8`, D44 amendment); the RTC computes alarm matches
  analytically and models wakeup periods and WUTF.  The machine-ready
  reset keeps a timer armed/requested during `realize()`/`build()` and
  passes `keep_timer` to `reset()` (U392, `44f73a364a`).  RTC PRER
  divisors and write rules (`efc6ef50a3`, U391): `ck_spre = rtcclk_hz /
  ((PREDIV_A+1)*(PREDIV_S+1))`, SSR shadow-valid flag, two-RTCCLK
  RSF/BYPSHAD, WPR not re-locked by system reset (RM0436 50.3.9), WUTR
  writable only with `WUTE=0`, WUCKSEL/WUTR/PRER docs.  RCC->RTC clock
  ports (`90541e25be`, U393): RTC consumes `rtc_ck` from `Rcc` with
  exact phase across rate changes; at reset the gated clock stops the
  calendar/SSR/wakeup/RSF, INITF stays 0, TR/DR/PRER writes are refused
  and no timer is armed; a fixed `rtcclk_hz` still overrides for pure
  models.  W5 note: `handoff_boot` does not program `RCC_BDCR`, so a
  boot without TF-A must program the RCC first (D78's direct-boot
  variant pre-configures RCC/clocks and `RCC_BDCR` = `0x00110021` in
  the machine definition construction path).  Pinned TF-A programs
  `RCC_BDCR` itself (section 4.5, D87/D10), so the full boot does not
  depend on the handoff doing it; only no-TF-A boots do.  The M4 second instance
  runs after A7 boot, not in the W4/W5 first boot.
- EXTI: per-core outputs over link `irq` ports.
- I2C v2 on I2C4 and STPMIC1 landed (`5d0db15dd0`, U372; G8;
  `hw/i2c/stm32-i2c-v2.c`, `hw/misc/stpmic1.c`): 7-bit master with
  CR2/ISR/ICR, repeated start, autoend and reload, 1-byte RXDR/TXDR
  accesses, `VMState` with validated `post_load`; STPMIC1 is a minimal
  256-byte C I2C slave (`VERSION_SR=0x21` read-only,
  `MAIN_CONTROL`/`BUCK2`/`LDO3`/reg `0x33`, last-addressed-register read,
  `VMSTATE_I2C_SLAVE`) because Python cannot be an I2C slave.  Tests:
  `tests/qtest/stm32-i2c-test.c` (registers, IRQ/ICR, PMIC, repeated
  start, reload, autoend, ADD10 rejection, mid-transfer migration).
  Machine wiring of I2C4/STPMIC1 landed as W5 stage S2 (`qemu:U461`,
  `e8f003189f`, D87/D8(a)): a generic SoC `i2c` map with `stpmic1` at
  0x33 on an `i2c-bus`, one model IRQ on EVT SPI 95, DECPROT 5 gate
  kept, ERR SPI 96 unwired as debt `qemu:U465`; the pinned DTB's EXTI
  line 24 / runtime GIC delivery is the S6 risk `qemu:U466`
  (`machine-definition-schema.md` section 7, section 4.5).
- Static secure map (G11, approved; narrowed by the user 2026-12-25;
  implemented `7a59d81080`, U380; all DECPROT gates `bbfbd607b0`,
  U383; 80 since D90): only the boot ROM is permanently secure-only in the machine
  (`SECURE_ONLY = ('rom',)`), mapped into the `secure` view only.
  SYSRAM sits behind the ETZPC TZMA1 port, all 80 assigned DECPROT
  indices sit behind `pyqemu-attrs-gate` driven by the ETZPC (6 memory
  nodes, 71 one-block devices and the TT_FDCAN/ADC/ETH SVD groups; 12
  reset-secure at reset: STGENC, BKPSRAM, IWDG1, USART1, SPI6, I2C4,
  RNG1, HASH1, CRYP1, DDRCTRL, DDRPHYC, I2C6; index 6 is reserved,
  D90), TAMP/BSEC and GPIOZ (`SECCFGR`, the C `stm32mp1-gpio`, D90) keep
  their own register security, and DDR sits behind the real TZC-400.
  All are openable by secure firmware; the machine docstring does not
  derive the map from ETZPC reset defaults (the old `secure-status` /
  ETZPC-default wording is superseded).  Since `qemu:U395` the six
  memory targets (BKPSRAM, SRAM1..4, RETRAM) sit behind
  `pyqemu-attrs-iommu` IOMMU ports instead of gates (75 gates, 6 ports;
  the RAM-target paragraph above); the U396 CCU gate and strict-gate
  check landed (`690016b215`).

### 6.3 SVD and firmware provenance (D76, D22, D74)

- The official ST STM32MP157 SVD zip is the chosen source for now;
  URL `https://www.st.com/resource/en/svd/stm32mp1-svd.zip` (G10,
  2026-12-24; D76 note). The user downloaded it manually: zip sha256
  `f758a3f2f8c734812850086e0894035efdea39a9ff2266a6c8996d16970a6897`,
  size 1257897 bytes; inside,
  `STM32MP1_svd/STM32MP1_svd_v1.1/STM32MP157x.svd` is ST v1.7 with
  `SPDX-License-Identifier: Apache-2.0`, sha256
  `141e7a4fdb0438bf4ea9fe41439d9f8e7a834021896c22d4ef22a11c8c9ed14f`,
  size 5123859 bytes. Local gitignored copies:
  `.cache/stm32mp1-svd.zip` and `.cache/STM32MP157x.svd`; the
  extracted SVD is also seeded into the user state cache at
  `~/.local/state/qemu/inputs/sha256/141e7a4f.../STM32MP157x.svd`. The
  earlier mirror pin (`fullyautomated/st-svd` at
  `68cdcb4b913ad356422034f1965d9d287395f12a`, same internal SVD hash)
  is no longer the chosen source.
- The SVD is not vendored; its metadata is recorded in
  `pyqemu/machines/catalogue.toml` (D22, D76), landed as
  `ca7fdcaf32` (U368): the `stm32mp157-svd` entry pins the ST zip
  sha256 and size, the extracted member `STM32MP157x.svd` (ST v1.7)
  sha256 `141e7a4f...ed14f` and size 5123859, and Apache-2.0. The
  catalogue does not extract archive members, so an automatic fetch of
  the zip URL fails the hash check; the cache is seeded with the
  extracted file or passed as a local input, and the file stays
  non-vendored. `tests/pyqemu/test_catalogue.py` covers the pin.
- `SVD-ALTERNATE-UNRESOLVED` (landed `627b748c1e`, U368): an
  `alternateRegister` naming no normal-form register of its cluster is
  kept in the normal form at its document position with that warning,
  amending the U264 rule (`machine-definition-schema.md` section
  3.1.1); an empty `<alternateRegister/>` stays an alternate view.
  The MP157C-DK2 machine definition (`319cb955ff`) imports the pinned
  SVD, and `tests/pyqemu/test_stm32mp157c_dk2.py` uses a synthetic test
  SVD so it runs without the ST file.  The no-vendoring check
  (`4154deb23a`, U389) allows `catalogue.toml`, `meson.build`, `*.py`
  and `*.S` under `pyqemu/machines`, rejects any other file or
  directory, and still checks allowed files against the pinned sha256s
  (`tests/pyqemu/test_catalogue.py`).
- The antmicro overlay file (`STM32MP157x.svd.gz`, see
  `renode/tools/dts2repl/dts2repl/overlay/st,stm32mp157.repl:1-9`; path
  not verified in this checkout) is ST v1.6 without a licence header,
  sha256
  `b92adf02c84a767a27ac1f7bbfe571ea970a291a289050095fe4a01bff18fdbb`,
  and is rejected in favour of v1.7. D62 covers the user's own models.
- W5 boot images (2026-12-28, user choice A; `qemu:U398` for
  `qemu:U375`; D22 and D74 notes): ST OpenSTLinux Starter Package
  7.0.0 for STM32MP1, archive
  `FLASH-stm32mp1-openstlinux-6.18-yocto-wrynose-mpu-v26.11.06.tar.gz`
  (Yocto wrynose, Linux 6.18.37, st-image-weston) from
  `https://www.st.com/cloudfront/publish/STM32MP1_OpenSTLinux_Starter_Package/7.0.0/en/`,
  sha256 `4f70ec442d8e5caf13c56c906fd115ebd127c06862e2535658f3b840d3a09b38`,
  1174220502 bytes; licence record
  `https://wiki.st.com/stm32mpu/wiki/OpenSTLinux_licenses` (top-level
  ST SLA plus per-component licences). Catalogue entry
  `stm32mp1-openstlinux`, kind `firmware`: the archive pin plus 18
  pinned members under
  `stm32mp1-openstlinux-6.18-yocto-wrynose-mpu-v26.11.06/images/stm32mp1/`
  (the MP157C-DK2 OP-TEE SD-card set: `fsbl`, `fw-config`, `fip`,
  `fip-manifest`, `optee-header`/`-pager`/`-pageable`, `uboot`,
  `uboot-dtb`, `kernel` (uImage), `kernel-zimage`, `dtb`, `metadata`,
  `flashlayout`, and the `bootfs`/`vendorfs`/`rootfs`/`userfs` ext4
  images; rootfs is 557473792 bytes). `InputCache.member(entry, role)`
  verifies the archive (constant-memory chunked hash), streams the
  member out (`tarfile` `r|*`, no `extract`), checks size and sha256
  and installs it in `<cache>/inputs/sha256/<member sha256>/<basename>`;
  a verified slot is reused without reading the archive (otherwise one
  extraction takes several seconds on the 1.17 GB archive).
  `InputCache.members(entry, roles)` extracts a whole set in one
  archive pass (one archive hash, one decompression; cached slots are
  skipped and an all-cached set never opens the archive), which is the
  W5 path for the boot set; a failed slot write is reported as a cache
  slot error, and a role may not be spelled like another member's
  path.  `member_bytes` returns small members in memory (64 MiB
  limit). The
  ST site needs a login: the archive was downloaded manually and is
  seeded in the user state cache
  (`~/.local/state/qemu/inputs/sha256/4f70ec44.../`); never committed.
  `tests/pyqemu/test_catalogue.py` covers the pin and the extraction
  with synthetic tar archives; the opt-in `SeededOpenSTLinuxTest`
  (`PYQEMU_OSTL_TEST=1`, skipped unless the archive is seeded in the
  user cache) extracts all 18 real members into the user cache.
- Firmware provenance (`qemu:U399`, D22 note, user choice A): the IR
  `SourceKind` has a `firmware` kind, and
  `ResolvedMember.provenance(location=None)` returns
  `Provenance('firmware', <entry id>, location,
  catalog_sha256=<member sha256>)`; `location` defaults to the member's
  path in the archive (unique and cache-slot independent), and a caller
  may pass the role or another locator instead.  The archive itself is
  never cited: `ResolvedInput.provenance()` still refuses a `firmware`
  input and points at the member method.  A W5 `FirmwareImage` or
  `BootSpec` therefore cites the pinned member it loads, validation and
  `prepare` accept it unchanged, and re-reading a cited member whose
  cache slot no longer matches its pin (`ResolvedMember.read_bytes`,
  `InputCache.member`) is a `ProvenanceError`
  (`tests/pyqemu/test_catalogue.py` `test_member_provenance`).  The W5
  loader that turns a pinned member into a firmware load is the generic
  `MaskRomTarget` with the STM32MP1 adapter (D87/D6, `qemu:U460`,
  `b15c2fb94f`); its tests are `qemu:U460`.  The debug members
  `fsbl-elf`, `bl32-elf`, `uboot-elf` and `bl2-dts` are pinned for
  symbolized debugging (D87/D9, `qemu:U463`, `d03a9b6c91`; the entry now
  lists 22 members, `tests/pyqemu/test_catalogue.py`).  Licence records stay archive-level
  (`qemu:U400`, D22 note).

### 6.4 Link mapping for the M4 second instance (D59/D60)

- IPCC halves; HSEM and RCC accessed by the M4 through M2; MCU
  SRAM/RETRAM through M1; M4 hold/reset over a gpio port.
- Remoteproc writes M4 code into shared RAM, so the M4 instance needs
  a TB flush on release (**I**).
- The M4 second instance starts after A7 boot, not in the W4/W5 first
  boot (G9).
- Debugging (D91, U490; `pyqemu-gdb.md` section 6): the DK2 instance
  takes `gdb=` on `Machine.spawn`/`Machine.local` (or the launcher's
  `--gdb tcp|unix`); its endpoint shows the two A7s as threads `p1.1`,
  `p1.2` (one inferior; an explicit `add_cluster()` for the A7s keeps
  one inferior with an explicit id).  The M4 instance (G9), or the M0
  instance of `qemu:U488`, is a second spawn with its own `gdb=`: its
  own endpoint, stopped independently (in lockstep the DK2 waits at the
  barrier while it is stopped).  Reading the GIC distributor from gdb
  on the 2-CPU DK2 dereferences `current_cpu == NULL` in
  `hw/intc/arm_gic.c` until `qemu:U407` lands: do not `x` the GICD
  range from gdb before then.  Recipe: `workflows/pyqemu-gdb.md`.

### 6.5 Risks

TF-A DDR/clock polling, PMIC absence, SD boot media, OTP contents,
CNTFRQ vs STGEN (`cntfrq` prop, `target/arm/cpu.c:1318`), secure
assignment.

### 6.6 Private Renode reference: verified boot handoff and stubs (D62)

Survey of the user's private Renode models (D62; no project names are
recorded here). Marks as elsewhere: **R**/**I**/**U**.

- **Reference status (R/I):** the reference verifies the CPU0 chain
  TF-A -> SP_MIN or OP-TEE -> U-Boot -> Linux; SMP (CPU1 wake) is not
  verified.
- **Mocked boot handoff (R/I):** the emulator hook intercepts CPU0 at
  PC=0: parses the STM32 v1 image header, loads the payload at
  `load_address - sizeof(header)`, writes the `BootAPIContext`
  (`boot_api_context_t` layout) at `0x2FFC0000`, sets `r0=0x2FFC0000`
  and `PC=image_entry_point`. Mask ROM contract to preserve (D74): TAMP
  BKP4 magic `0xCA7FACE1`, BKP5=entry, SGI 8 from TF-A, CPU1 WFI loop.
- **Reference stub caveats (R/I):** the private ROM stub is not usable
  unmodified in QEMU (reads IFSR instead of `GICC_IAR`; no GICC
  group/PMR init on CPU1; primary `bx lr` depended on the emulator PC
  hook) and CPU1 never woke in the reference; the rewritten QEMU stub
  must be tested.
- **Boot stubs the reference needed (R):** DDR fake controller ready
  values (`DDRCTRL` STAT=1, DBGCAM=`0x36000000`, SWSTAT=1, `DDRPHYC`
  PGSR.IDONE=1), DDR size aliasing check, RCC ON->RDY / SET-CLR / RDY
  bit 31, PWR OR, TZC gate keeper request->status; BSEC/HSEM/STPMIC1
  Python models (IronPython 2 syntax; porting needs `//`, `bytes`) with
  HSEM one-owner sync path and STPMIC1 as a C I2C slave.  W4 final
  status: the D74 ready values/hooks and RCC Python peripheral are in
  the machine (`319cb955ff`); the real TZC-400 C device is wired in
  place of the old `svd_stub` gate-keeper placeholder (`7a59d81080`,
  U380); BSEC/HSEM/RNG/RTC/IPCC/TAMP Python ports landed (`3a13c1ea19`,
  U373); the STPMIC1 C slave and I2C v2 landed (`5d0db15dd0`, U372);
  the rewritten A32 ROM stub and CPU1 handoff landed and are tested
  (`7576ad5aef`, U374).  The M4 second instance is not wired yet.
- **SDMMC/eMMC reference (R/I):** user-authored SDMMC model with sector
  addressing (`BlockSize * arg`), EXT_CSD without boot partitions, FIFO
  and IDMA single buffer (LLI declared but not enabled), `ICR` does not
  clear flags (fix in QEMU); reference eMMC image is user-area only with
  FSBL passed as a file, while official ST STM32MP15x images put FSBL in
  BOOT1/BOOT2 (QEMU `emmc` supports `boot-partition-size`,
  `docs/system/devices/emmc.rst`). Landed: the SDMMC2 C qdev with FIFO,
  IDMA single+LLI, DTEN/CMDTRANS flow and ICR flag clearing (`d1ce0b51f4`,
  U370), and per-partition eMMC `file(+offset)` backing with
  erase-preserving 0xFF reads/sparse RMW writes (`f15cf84a18`, U369).
  Emulator-side hacks in that fork (TrustZone/EL3, GIC SGI->IRQ, CSD
  STRUCTURE=2, IWDG /1024, I2C target) are either already in QEMU or
  not needed; C qdev SDMMC landed, I2C v2 + STPMIC1 landed (`U372`),
  the ROM stub and CPU1 bring-up are tested (`U374`); IWDG and machine
  wiring remain open (W5).
- **Licensing note (D62):** the Python models and ROM stub sources are
  user-authored (D62), reusable with renaming; upstream Renode model
  behaviour is MIT (rewrite, do not copy code); the SVD is per D76.
  Official ST STM32MP15x firmware images are the intended boot images
  (not the private-project images). G14 wording (2026-12-24) is kept
  unchanged; no private project names or paths appear in tracked files.

### 6.7 Gate startup and remap cost measured (U401, 2026-12-28)

`tests/pyqemu/stm32mp157c_gate_bench.py` measures the cost of the 81
pyqemu-attrs-gate views of the DK2 machine (U396 left it unmeasured).
Topology: pinned ST SVD `stm32mp157-svd` (ST v1.7, sha256
`141e7a4fdb0438bf4ea9fe41439d9f8e7a834021896c22d4ef22a11c8c9ed14f`,
123 peripherals), 81 gates and 81 `<id>-bus` views (6 memory nodes, 72
one-block devices, the TT_FDCAN/ADC/ETH groups).  Host: Intel Core
i9-9900K (8 cores, 16 logical CPUs), Ubuntu 26.04.1, host load average
2.34 at start / 2.29 at end.  Build: arm-softmmu
`--enable-debug --enable-asan --enable-ubsan --enable-python-bindings
--enable-pxdgen --disable-docs`, `-Doptimization=0`, GCC 15.2.0; a
debug sanitizer build, not an optimized one.  Command (CWD `<src>`, the
source tree root; `<build>` is the configured build tree; the pinned ST
SVD is read from the per-user input cache
`~/.local/state/qemu/inputs/sha256/141e7a4f...ed14f/STM32MP157x.svd`
unless `--svd` or `PYQEMU_STM32MP157_SVD` is set; environment of
tests/pyqemu/meson.build):

    LD_PRELOAD=$(gcc -print-file-name=libasan.so) \
    ASAN_OPTIONS=detect_leaks=0:abort_on_error=1 \
    UBSAN_OPTIONS=halt_on_error=1:print_stacktrace=1 \
    PYQEMU_PKGDIR=<build>/pyqemu PYQEMU_MODULE=qemu._qemu_arm \
    <build>/pyvenv/bin/python3 <src>/tests/pyqemu/stm32mp157c_gate_bench.py \
        --startup-runs 5 --remap-runs 3 --commits 20

Startup runs `Machine.local` in a fresh child per run (SVD import,
pure-Python `machine_ir`/`prepare`, then QEMU `qemu_init` through the
construction hook and realize to ready).  The gate-less control removes
only the 80 DECPROT firewall overrides from `secure_overrides()` (487
since D90: 80 `<id>-bus` view adds, 80 gate/port device adds, 87
moved target mappings, 240 ETZPC IRQ links; the U401 run had 493
overrides: 81 `<id>-bus` view adds, 81 `<id>-gate` device adds, 88
moved target mappings, 243 ETZPC IRQ links, and dropped 492 with 87
moves before `qemu:U402` added the `memory.fdcan_mram` move, counted
from the current IR, not re-run; the 487 were re-run 2026-12-30 on the
non-sanitizer `qemu-wt-u472-build-fast` with one run per variant,
topology only, no timing figures recorded); the boot-ROM secure-only
override, the TZMA1 `sysram-bus` view and the ETZPC override are kept,
so the difference isolates the 80 firewalls.  The child checks the
firewall counts (`gates`: 74 gates + 6 ports; `memgates`: 80 gates +
0 ports; `nogates`: none; 81 gates in the U401 run), `dropped_overrides`
(0/487; 0/492 in the U401 run) and that ROM stays in
`secure` and SYSRAM in `sysram-bus`.  Remap is one topology commit:
`Region.unmap()` of a machine-owned 4 KiB RAM region added at
`0x80000000` in the hook, on a ready machine
(`memory_region_del_subregion()` -> `memory_region_transaction_commit()`
-> `flatviews_reset()`, which re-renders the FlatView of every
AddressSpace).  A DECPROT write (`etzpc_write_decprot()` ->
`qemu_set_irq()` -> `pag_deny_in()`) commits no memory topology and is
not the measured event.  All six remap children checked that the
scratch region becomes unreadable and the USART2 gate stays readable;
the script exits non-zero if either check fails.

Raw timing values from the U401 run, kept as historical measurements
(81 gates, 87 moves; not re-measured after the 88th move of U402),
in ms (the script emits `*_ns`; divided by 1e6 and
rounded to 0.001 ms; 5 startup runs per variant, 3 remap runs x 20
commits; every remap `RAW` JSON line carries `"scratch_unmapped": true,
"gate_read_stable": true`):

    startup gates   construct_ms [773.396, 774.233, 752.083, 749.551, 816.808]
    startup nogates construct_ms [269.873, 270.051, 270.146, 271.776, 272.080]
    startup gates   prepare_ms   [151.352, 151.943, 148.216, 148.495, 147.119]
    startup nogates prepare_ms   [101.551, 100.988, 99.085, 100.296, 102.387]
    startup gates   load_svd_ms  [825.631, 818.489, 807.584, 798.208, 808.163]
    startup nogates load_svd_ms  [814.450, 817.951, 813.636, 825.619, 826.526]
    remap gates run0 [4.870, 4.658, 4.392, 4.507, 4.307, 4.313, 4.391, 4.304, 4.316, 4.413, 4.443, 4.562, 4.458, 4.292, 4.396, 4.309, 4.384, 4.287, 4.263, 4.322]
    remap gates run1 [4.504, 4.477, 4.490, 4.473, 4.773, 4.619, 4.634, 4.656, 4.421, 4.349, 4.423, 4.319, 4.446, 4.301, 4.341, 4.452, 4.290, 4.567, 4.574, 4.322]
    remap gates run2 [4.415, 4.513, 4.399, 4.517, 4.327, 4.318, 4.489, 4.320, 4.414, 4.349, 4.431, 4.444, 4.471, 4.350, 4.608, 4.312, 4.407, 4.284, 4.461, 4.647]
    remap nogates run0 [1.713, 1.756, 1.642, 1.665, 1.607, 1.687, 1.605, 1.617, 1.598, 1.597, 1.605, 1.602, 1.593, 1.738, 1.580, 1.593, 1.567, 1.562, 1.560, 1.557]
    remap nogates run1 [1.734, 1.731, 1.614, 1.631, 1.575, 1.690, 1.571, 1.586, 1.564, 1.569, 1.577, 1.577, 1.558, 1.708, 1.546, 1.562, 1.536, 1.532, 1.523, 1.524]
    remap nogates run2 [1.697, 1.725, 1.728, 1.666, 1.569, 1.686, 1.563, 1.580, 1.551, 1.550, 1.574, 1.561, 1.638, 1.567, 1.679, 1.556, 1.523, 1.533, 1.519, 1.525]

Medians/ranges: startup construct median 773.396 ms (range
749.551-816.808) with gates and 270.146 ms (269.873-272.080) for the
gate-less control (delta 503.250 ms); SVD import median 808.163 ms vs
817.951 ms (raw above, not gate-related); pure-Python prepare median
148.495 ms vs 100.988 ms (delta 47.507 ms); remap commit median
4.414 ms (range 4.263-4.870, n=60; per-run medians 4.388, 4.462,
4.414) with gates and 1.580 ms (1.519-1.756; per-run medians 1.604,
1.573, 1.568) with the gate-less control (delta 2.834 ms).  The medians
are the cited figures; the raw per-commit arrays above back every
number.

#### U395 re-measurement: RAM IOMMU ports (2026-12-28)

`qemu:U395` puts BKPSRAM, SRAM1..4 and RETRAM behind
`pyqemu-attrs-iommu` ports (75 gates, 6 ports, 81 `<id>-bus` views;
74/6/80 since D90).
The bench gained a `memgates` variant (the pre-U395 topology: the child
sets `dk2.PORT_MEMORY = ()` before `machine_ir()`, so all 80 firewalls
are gates; 81 in the U395 run) and an `exec` mode: a small machine of
its own (one
cortex-a15 with EL3, 64 KiB boot RAM at 0, a 128 KiB SRAM at
`0x30000000` driven by an ETZPC's DECPROT 80 lines) where a secure CPU
runs from the SRAM 100000 iterations of a five-instruction loop (`ldr`,
`add`, `str` of an SRAM word, `subs`, `bne`), then PSCI SYSTEM_OFF; the
wall time of `Machine.run()` is measured.  Exec variants: `control`
(plain RAM in the system memory), `port` (behind the port, DECPROT
`0b11`), `gate` (behind a `pyqemu-attrs-gate`, `0b11`: the pre-U395
path) and `port_ro` (DECPROT `0b01`, the SRAM reached through an NS=1
section: non-secure fetches through the port's filter region; the
loop's data word is in the boot RAM).  Every exec child checks
`status == 0` and that the loop word reached 100000.  Same host (Intel
Core i9-9900K, 16 logical CPUs, Ubuntu 26.04.1), same debug
ASan+UBSan `-O0` arm-softmmu build configuration as U401 (GCC 15.2.0,
build tree `qemu-wt-u395-build`, worktree branch `qemu/u395` on
`17561cf973` plus the staged U395 change), same environment.  Command
(CWD the source root):

    LD_PRELOAD=$(gcc -print-file-name=libasan.so) \
    ASAN_OPTIONS=detect_leaks=0:abort_on_error=1 \
    UBSAN_OPTIONS=halt_on_error=1:print_stacktrace=1 \
    PYQEMU_PKGDIR=<build>/pyqemu PYQEMU_MODULE=qemu._qemu_arm \
    <build>/pyvenv/bin/python3 tests/pyqemu/stm32mp157c_gate_bench.py \
        --startup-runs 7 --remap-runs 3 --commits 20

(defaults: `--exec-runs 3 --exec-iters 100000`).  The host was shared
with unrelated jobs: load average 5.39 at start, 3.83 at end, so the
startup figures are noisy (the first `gates` runs were inflated);
an earlier default-option run (5/3/10, load 2.22 -> 5.10) was noisier
still for startup/remap and is not cited; its exec whole-run medians
(control 1.888 ms, port 2.577 ms, gate 20297.574 ms, port_ro
19469.472 ms) are fixed-cost dominated like the ones below (see the
marginal measurement).  Raw values of the cited run, ms (`*_ns` / 1e6; every
remap child reported `scratch_unmapped` and `gate_read_stable` true;
counters are the firewall's `[blocked, forwarded]`):

    startup gates    construct_ms [1446.301, 1086.801, 911.773, 909.097, 856.032, 824.656, 835.403]
    startup gates    prepare_ms [318.728, 213.608, 195.828, 191.614, 189.560, 152.283, 159.240]
    startup memgates construct_ms [785.177, 895.247, 939.311, 900.990, 1136.606, 836.163, 746.108]
    startup memgates prepare_ms [153.881, 149.019, 239.892, 181.236, 198.899, 154.780, 152.096]
    startup nogates  construct_ms [262.883, 262.353, 263.364, 262.891, 273.527, 269.196, 271.903]
    startup nogates  prepare_ms [101.099, 102.349, 100.935, 106.321, 109.876, 100.231, 102.951]
    remap gates run0 [4.587, 4.567, 4.427, 4.506, 4.463, 4.439, 4.554, 4.416, 4.407, 4.461, 4.610, 4.515, 4.662, 4.834, 4.681, 4.641, 4.624, 4.498, 4.419, 4.470]
    remap gates run1 [4.624, 4.699, 4.483, 4.528, 4.583, 4.519, 4.730, 4.496, 4.496, 4.561, 4.499, 4.699, 4.680, 4.683, 4.787, 4.528, 4.696, 4.482, 4.420, 4.661]
    remap gates run2 [4.713, 4.681, 4.778, 4.882, 4.873, 4.663, 4.658, 4.650, 4.482, 4.710, 4.733, 4.564, 4.520, 4.714, 4.567, 4.738, 4.726, 4.587, 4.531, 4.650]
    remap memgates run0 [4.496, 4.469, 4.337, 4.303, 4.413, 4.280, 4.339, 4.459, 4.550, 4.349, 4.444, 4.294, 4.333, 4.522, 4.271, 4.426, 4.398, 4.315, 4.325, 4.315]
    remap memgates run1 [4.386, 4.497, 4.314, 4.352, 4.397, 4.273, 4.259, 4.388, 4.366, 4.454, 4.292, 4.456, 4.336, 4.379, 4.242, 4.287, 4.512, 4.437, 4.275, 4.441]
    remap memgates run2 [4.479, 4.403, 4.377, 4.273, 4.451, 4.311, 4.366, 4.368, 4.368, 4.525, 4.707, 4.562, 4.469, 4.631, 4.430, 4.355, 4.302, 4.247, 4.306, 4.340]
    remap nogates run0 [1.788, 2.121, 2.089, 1.961, 1.946, 2.022, 1.943, 1.979, 1.785, 2.213, 2.055, 1.907, 1.590, 1.792, 1.588, 1.621, 1.856, 1.564, 1.550, 1.532]
    remap nogates run1 [1.730, 1.676, 1.565, 1.594, 1.595, 1.603, 1.625, 1.557, 1.593, 1.533, 1.558, 1.657, 1.568, 1.630, 1.574, 1.916, 1.697, 1.613, 1.598, 1.503]
    remap nogates run2 [1.857, 1.651, 1.614, 1.599, 1.846, 1.626, 1.592, 1.623, 1.570, 1.565, 1.581, 1.566, 1.551, 1.579, 1.568, 1.610, 2.434, 1.569, 1.553, 1.522]
    exec control  run_ms [1.394, 1.288, 1.310] counters None
    exec port     run_ms [1.353, 1.384, 1.455] counters [0, 0]
    exec gate     run_ms [20149.143, 19971.571, 21226.688] counters [0, 700009]
    exec port_ro  run_ms [20167.727, 19789.755, 19274.498] counters [0, 500004]

Medians: startup construct 909.097 ms (gates: 75 gates + 6 ports),
895.247 ms (memgates: 81 gates), 263.364 ms (nogates): the ports'
startup difference from gates (+13.850 ms) is inside the noise of this
run; prepare 191.614 / 154.780 / 102.349 ms (noisy likewise).  Remap
commit median 4.587 ms (range 4.407-4.882, n=60) with the ports,
4.368 ms (4.242-4.707) with 81 gates, 1.611 ms (1.503-2.434) without
firewalls: the six ports cost about 0.22 ms more per topology commit
than six gates (a port has two AddressSpaces of its own, downstream and
filter, beside its view; a gate one).  The exec values of that run
(100000 iterations only) are dominated by the fixed cost of
`Machine.run()` (vCPU start, translation, PSCI off) and are not a
per-iteration figure; the marginal cost is measured below.

Marginal execution cost (2026-12-28, after review): the same exec mode
at several iteration counts, the cost per iteration being the slope
between two counts (the fixed cost cancels).  Same host, build tree
and environment as above, load average 1.75 at start / 1.99 at end;
commands (CWD the source root, environment as above):

    for n in 10000 100000 1000000; do
      <build>/pyvenv/bin/python3 tests/pyqemu/stm32mp157c_gate_bench.py \
          --variants= --exec-variants control,port --exec-runs 3 \
          --exec-iters $n
    done
    for n in 10000 100000; do
      <build>/pyvenv/bin/python3 tests/pyqemu/stm32mp157c_gate_bench.py \
          --variants= --exec-variants gate,port_ro --exec-runs 3 \
          --exec-iters $n
    done

Raw `run_ns` / 1e6 (ms), 3 runs each, then the median:

    control    10000 [1.099, 1.103, 1.137] 1.103
    control   100000 [1.382, 1.302, 1.273] 1.302
    control  1000000 [3.426, 3.434, 3.347] 3.426
    port       10000 [1.087, 1.124, 1.062] 1.087
    port      100000 [1.235, 1.355, 1.299] 1.299
    port     1000000 [3.503, 3.445, 3.356] 3.445
    gate       10000 [1949.271, 1946.995, 1986.443] 1949.271
    gate      100000 [20089.231, 19667.559, 20024.324] 20024.324
    port_ro    10000 [1899.399, 1897.390, 1937.098] 1899.399
    port_ro   100000 [19096.412, 18843.978, 19218.987] 19096.412

Slopes of the medians: control 2.36 ns per iteration (100000 ->
1000000; 2.21 ns for 10000 -> 100000), port 2.38 ns (2.36 ns), so an
open port RAM runs at plain-RAM speed within the noise of this
measurement (the fixed cost of a run is about 1.08 ms for both); gate
200.8 us per iteration and port_ro 191.1 us (10000 -> 100000).  For
the same quantity (marginal time per iteration of this five-instruction
loop), the old MMIO gate is about 84000 times slower than the port
(200.8 us vs 2.38 ns), because every fetch and access of the gate path
is an MMIO dispatch and TCG executes from MMIO one instruction per
translation block (seven gate accesses per iteration: 700009 forwarded
in the run above).  A `0b01` RAM runs non-secure code at nearly the
gate's speed (five fetches per iteration through the filter region:
500004 forwarded), the price of exact per-direction semantics under a
direction-less TCG IOTLB.  The earlier "13.1/13.8 ns per iteration,
within 6%, about 14500 times" figures of this section divided whole-run
times including the fixed cost and are withdrawn.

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
- Boot: manual bring-up check step by step — FSBL/TF-A (BL2), OP-TEE
  (BL32), U-Boot, Linux; no direct-boot Linux smoke gate (G13).

## 8. Task decomposition (proposed waves W1-W5)

From report section 7; roster names are the orchestrator's default or
heavy implementer roles. Dependent work waits for the next wave.

| Wave | Epic | Roster | Scope (file set) | Verify |
|---|---|---|---|---|
| W1 | E4 | default | Multi-CPU board: `pyqemu/qemu/pyqemu-board.c`, `pyqemu/board.py`, `pyqemu/qemu/_qemu.pyx` (args), `pyqemu/construct.py` | `meson test pyqemu-highlevel-arm pyqemu-construct-arm` plus the new `pyqemu-smp-arm` |
| W1 | E4 | heavy | Views and link props: `pyqemu/qemu/pyqemu-board.c`/`.h`, `pyqemu/qemu/_qemu.pyx`, `pyqemu/board.py` | `pyqemu-memory-arm` plus a secure-view test |
| W2 | E5 | default | IR views/links/CPU-source/boot/shared_memory: `pyqemu/ir.py`, `pyqemu/construct.py`, `pyqemu/overrides.py` | `pyqemu-ir`, `pyqemu-construct`, `pyqemu-overrides` |
| W2 | E5 | default | DTS reader: `pyqemu/dts.py` | new `pyqemu-dts` |
| W3 | E7/E8 | heavy | M1 `RAM_FD` plus spawn handoff (done, U356) | `pyqemu-shared-ram-<target>`, `pyqemu-shared-ram-linked-<target>` |
| W3 | E8 | heavy | M2 sync proxy (hybrid) (done, U358) and per-port `Attrs` template plus initiator gate (D71, D72; D72 done U357) | — (covered by the two-child + doorbell tests); section 3.2 status |
| W3 | E10 | default | Multi-core icount shift | — (SMP tests under icount RR) |
| W4 | E6/E11 | — | STM32MP1 `svd_stub` blocks (RCC as Python peripheral, PWR, TAMP, STGEN, DDRCTRL/PHY, SYSCFG, DBGMCU, RSTSCLRR; unlisted -> SVD reset values) with D74 ready hooks; Python ports (BSEC/HSEM/RNG/RTC/IPCC/TAMP) with virtual-time/timer/clock facilities; eMMC hardware partitions, `file(+offset)`, 0xFF erased fill, sparse writes, volatile-backing warning; SDMMC2 C qdev (FIFO, IDMA single+LLI, `STA`/`ICR`/`MASK`); ETZPC/TZC-400 real faults (violation IRQ + bus error, DECPROT -> gate deny, U361 reset re-drive, TZMA ports); minimal I2C v2/STPMIC1; narrowed G11 secure map (ROM permanent; rest gate/TZMA U380; all 81 DECPROT gates U383 `bbfbd607b0`, landed 2026-12-27); rewritten A32 ROM stub source/blob; C devices in `hw/` — landed 2026-12-25 | device tests added (`test_tz_gates`, `stm32-i2c-test`, `stm32-sdmmc-test`, `emmc-partition-test`, `test_stm32mp157c_dk2`, `test_stm32mp1_boot`, `test_stm32mp1_peripherals`, `test_peripheral_timer`, `test_peripheral_clock`) |
| W5 | E11 | — | Boot handoff from FSBL/TF-A -> OP-TEE -> U-Boot -> Linux step by step (D61, D68, D74); pin exact prebuilt MP157C-DK2 image; machine wiring of SDMMC1/I2C4/STPMIC1 and boot media image; ROM stub `build()` and mask-ROM `MaskRomTarget`; RCC programming before boot without TF-A; D69 direct boot optional, not the gate.  Stage 0 done (`qemu:U459`), D87 signed, staged S1-S6 in section 4.5, S1/S2 in `qemu:W67` | manual: boot log reaches BL2/BL32, U-Boot, Linux step by step; no direct-boot smoke |

W3 status, D72 part (`qemu:U357`, 2026-12-24, staged on `qemu/u357`):
`LinkPort(attrs=Attrs(...))` serving-side template and the generic
initiator gate `pyqemu-attrs-gate` (`pyqemu/qemu/pyqemu-attrs-gate.c`;
static `allow-secure`/`allow-nonsecure`, `raz-wi`, GPIO deny inputs
for a runtime controller, cleared by the gate's reset so the
controller re-drives them, as tz-ppc) are implemented and tested in
`tests/pyqemu/test_link_port.py`; `link.proto` unchanged,
`'mem.attrs'/1` still deferred (interconnect-protocol.md, U357
record). `qemu:U376` added per-direction deny inputs (unnamed inputs
0/1 deny both directions; named deny-{secure,nonsecure}-{read,write}
deny one direction; all or-ed, all cleared by reset and re-driven by
the controller; migrated with the direction subsection and pre_load
clear), and `qemu:U371`/`U361` landed the ETZPC/TZC-400 C devices that
drive them. The ETZPC wires `deny-secure` to unnamed 0 and the
non-secure read/write lists to the same-named inputs, so DECPROT
`0b01` is exact (D65). Machine wiring is `qemu:U380` (landed,
`7a59d81080`).

W4/W5 review (2026-12-24): outcomes are in section 9. W4/W5 tasks are
tracked in the todo-mcp store.

W4 status (final, 2026-12-25, HEAD `90541e25be`; W4 follow-up U383
`bbfbd607b0`, 2026-12-27): landed — TZC-400 and
ETZPC C devices with U361 reset re-drive (`21fa7f1ebd`, U371+U361),
SDMMC2 C qdev (`d1ce0b51f4`, U370), eMMC partition backing
(`f15cf84a18`, U369), attrs-gate per-direction inputs (`e656f8b2f3`,
U376), SVD-ALTERNATE-UNRESOLVED warning (`627b748c1e`), ST SVD
catalogue pin (`ca7fdcaf32`), MP157C-DK2 machine definition
(`319cb955ff`, U368), I2C v2 + STPMIC1 (`5d0db15dd0`, U372), TZMA
ports + reset-secure gates + real TZC-400 (`7a59d81080`, U380),
all-81 DECPROT gates (`bbfbd607b0`, U383),
A32 ROM stub + handoff (`7576ad5aef`, U374), Python peripherals +
`vtime_ns` (`3a13c1ea19`, U373), no-vendoring allowlist
(`4154deb23a`, U389), peripheral timer facility (`158ce870b8`, U386),
machine-ready keep-timer (`44f73a364a`, U392), RTC PRER/write rules
(`efc6ef50a3`, U391) and clock ports/RCC->RTC (`90541e25be`, U393).
W4 documentation pass (`79002d1ee4`, U377; this pass).  Open
follow-ups (store nodes, not closed): `qemu:U381` (U368 low nits),
`U384` (U380 low; item 4 fixed by `U383`), `U385` (U374 low), `U390`
(timer facility low and U391 low doc nits), `U394` (RCC->RTC low:
VSWRST write drops other bits, clock range above ~2 GHz doc, tuple/list
check, WUTWF gated, rtc_hz constants, `_realize` vtime,
RCC_RDLSICR/RTCDIVR reset and LSI confirmation, VSWRST backup regs,
DBP/TZCR/LSECSSD, W5 handoff RCC program, MAINTAINERS).  `U395` (RAM
DECPROT targets, user choice B 2026-12-28) is implemented: BKPSRAM,
SRAM1..4 and RETRAM behind `pyqemu-attrs-iommu` IOMMU ports (6.2, cost
in 6.7).  Closed on 2026-12-28: `U378` (`317e13f4c8`), `U379`
(`3109fb9740`), `U382` (`b7e626c551`), `U388` (`d45cb95925`, exit-phase
IRQ re-drive) and `U396` (`690016b215`, strict pinned-SVD gates, CCU in
the TT_FDCAN 0x3000 window, message RAM deferred, since modelled and
gated by `qemu:U402` in a 0x6000 window; 81-gate cost measured
by `qemu:U401`, section 6.7).  `qemu:U383` is closed with `bbfbd607b0`.
W5 risks (as recorded at the 2026-12-25 W4 final pass, with the
2026-12-29 stage-0 outcome; history kept):
`auth_status` vs TF-A `AUTH_NO=0` — **resolved choice D3** (keep
`0x7CFDD351` for unsigned images; BL2 only logs it: 0 silent, 1
failed, other "succeeded"; signed verification deferred `qemu:U464`);
signed-image checksum tolerance — **closed for the pinned image** (D1
keeps strict; the unsigned FSBL checksum 0x7B21EB passes);
D68 view loader — **replaced for W5** by D79/D87/D6: the generic
`MaskRomTarget` (`qemu:U460`), with `handoff_boot`'s one-shot debug
writes for S1 (D5(a), reset-reloaded loading revisited by S4);
RCC reset-domain/LSI confirmations — open (verify at S3/S4);
`handoff_boot` does not program `RCC_BDCR` — **downgraded** (D10):
pinned TF-A programs `RCC_BDCR` itself; only no-TF-A boots need it
(D78); TZMA1 `R0SIZE` TF-A sp_min pages-1 — **deferred / not
exercised** (`qemu:U406` deferred per D87/D10: the pinned chain is
OP-TEE, no sp_min); TIM15 clock calibration and guest system reset —
**resolved choice D88** (2026-12-30, option A: RCC `tim15` kernel clock
output plus a TIM15 input-capture peripheral, and a generic pyqemu
guest reset-request path wired from `RCC_MP_GRSTCSETR`; implemented by
`qemu:U472`); TZC-400 narrow reads — **fixed staged** by `qemu:U472`
(1/2-byte aligned reads return the byte lanes; narrower writes log and
return `DECODE_ERROR`).  The W4 user decisions and confirmations of
2026-12-25 are in section 9.

W5 status (in work: S1-S3 landed 2026-12-29/30, S4 diagnosed and D88
signed 2026-12-30, S4+ open in wave `qemu:W67`): stage 0 analysis done
2026-12-29 (`qemu:U459`, section 4.5) and D87 signed (`qemu:D87`).  S1
(`qemu:U460`, `b15c2fb94f`: stub blob default/SD context/`MaskRomTarget`
/boot script), S2 (`qemu:U461`,
`e8f003189f`: I2C4/STPMIC1), debug pins (`qemu:U463`, `d03a9b6c91`)
and S3 (`qemu:U469`, `0a9ec78be3`: DDRPHYC ZQ0SR0 ready value, BL2
`Memory size = 0x20000000 (512 MB)`, `BL2: Booting BL32`, OP-TEE early
console) landed; `qemu:U468`/`U469` closed.  S4 diagnosis (`qemu:U472`):
the `0x33806ff0` data abort was a byte read of TZC-400 CID0 and is
fixed (staged); OP-TEE then reaches `OP-TEE ST profile:
secure_and_system_services` and stops polling TIM15 `SR.CC1IF` (SVD
stub, 0 capture, `clk-stm32mp1-cal.c:144` panic), and the
`RCC_MP_GRSTCSETR` reset write is stored without resetting the machine.
D88 signed (`qemu:D88`, section 9); active S4 work is `qemu:U472`
(TIM15 clock + input capture, generic guest reset request), and the
`qemu:U470` abort is fixed.  `qemu:U467` (BL2 `Rev.?`/BSEC) is open;
this S4 docs pass is `qemu:U473` (`qemu:U471` was the S1-S3 pass).
Section 4.5 has the full S1-S3 results and the S4 stop-point detail.
Blockers recorded before stage 0 and
their outcome: D68 firmware view loader (replaced by D79/D87/D6
`MaskRomTarget`); pinning the exact prebuilt OpenSTLinux/TF-A/OP-TEE
image (G1, pinned 2026-12-28, section 6.3); ROM stub blob
`build_by_default` (D7(a): landed S1, `have_stm32mp1_rom_stub`);
machine wiring of SDMMC1/I2C4/STPMIC1 and the boot media image (SDMMC1/
media landed `qemu:U444`/`U446`, I2C4 landed S2 `qemu:U461`); and
RCC_BDCR programming when booting without TF-A (downgraded: TF-A
programs it; only D78's no-TF-A path needs it).
W5 risks to verify against the pinned image/firmware: `auth_status`
`0x7CFDD351` (resolved D3; BL2 logs "Bootrom authentication succeeded");
160-byte BootAPIContext vs public TF-A
148-byte layout (pinned BL2 only reads up to 0x93; D4 keeps 160);
signed-image checksum tolerance (closed strict, D1); TZMA1 `R0SIZE`
(deferred, `qemu:U406`); RCC reset-domain/LSI confirmations (open);
`qemu:U458` NSAID-0 expectation from the pinned fw-config (bit 0 of
`nsaid_permissions` 0x87FB87FB set; closed satisfied 2026-12-31 from
`/tmp/opencode/u481-boot.log`: U-Boot and Linux mmc0 IDMA reach DDR
with no `IDMATE`/`DECERR`/TZC failure); I2C4 ERR SPI 96 unwired debt
`qemu:U465`; EXTI line 24 / runtime
GIC delivery S6 risk `qemu:U466`; ROM signature
verification debt `qemu:U464`; `qemu:U467` (BL2 `Rev.?`/BSEC);
`qemu:U470` S4 segment: the OP-TEE `0x33806ff0` abort is fixed (TZC-400
narrow-read fix staged in `qemu:U472`); active work is TIM15 clock
calibration and guest reset under D88 (`qemu:U472`), with the next S4
stop point after D88 still open.  The W5 ordered stages S1-S6 and their
verification are in section 4.5.  Update (2026-12-30/31, D89/D90,
U472/U481): the D88 work, reset-reloaded firmware and DK2 USER button
landed in `62eb9f4b7f`, with D90 B1 (80 gates; GPIOZ is SECCFGR
pin-security): Linux registers the GPIOZ bank and runs `/init`.  U481
(`d1d790a1e5`) adds the LPTIM4 broadcast clockevent model (Python
`Lptim`, RCC `lptim1_k`..`lptim5_k`, DK2 SoC IR wiring), and the
opt-in full-chain boot reaches the serial login prompt
(`stm32mp1unknown login:`) at ~319 s guest time with 0 `rcu_preempt`
stalls (was 23; section 4.5).

W5 status update (2026-12-30/31, `qemu:U472` landed as `62eb9f4b7f`,
`qemu:U481` as `d1d790a1e5`, D89, D90, `qemu:U480` docs pass): D88's
RCC `hsi_ck`/`csi_ck`/`tim15_k` and TIM15 `Tim` capture, the generic
guest reset request (RCC `MPSYSRST`), reset-reloaded
`Machine.load_data` ROM blobs (D87 D5(b) revised by D89) and the DK2
`USER_BUTTON` (PA14, `BoardInputs`) landed.  The boot reaches U-Boot
autoboot (no download mode), env and extlinux, then Linux 6.18.37; the
false ETZPC DECPROT 6 gate from the OP-TEE header
(`STM32MP1_ETZPC_GPIOZ_ID=6`, reserved in RM0436 Table 94; GPIOZ is
pin-security in Table 87, `GPIOZ_SECCFGR` at `0x54004030`) that made
`stm32_pmx_get_mode` oops on GPIOZ+0x20 is removed by D90 B1 (80
gates, `RESET_SECURE` without index 6; GPIOZ the C `stm32mp1-gpio`
with `SECCFGR`; G11/U380/U383 docs and tests updated).  Linux now
registers the GPIOZ bank and runs `/init`.  U481 adds the Python
`Lptim` model (internally clocked up-counter, prescaler, ARR/CMP
matches, ARRM/CMPM flags, level IRQ, RM0436 write rules), RCC
`lptim1_k`..`lptim5_k` clocks and the DK2 SoC IR wiring of LPTIM1-5;
the opt-in full-chain boot reaches the serial login prompt
(`stm32mp1unknown login:`) at ~319 s guest time with 0 `rcu_preempt`
stalls (was 23; log `/tmp/opencode/u481-boot.log`).  `qemu:U458` is
closed satisfied from that log: U-Boot IDMA (`boot.scr.uimg` 4237
bytes read, uImage 9744896 B to DDR `0xc2000040`, "Verifying Checksum
... OK"; env saves "Writing to MMC(0)... OK") and Linux `mmci-pl18x`
mmc0 IDMA (ext4 r/w mounts, resize2fs, p8/p9/p11 mounts) reach DDR
through TF-A's TZC with unspecified attributes (non-secure NSAID 0),
with no `IDMATE`/`DECERR`/TZC failure; `qemu:U456` is not triggered and
stays open only for the residual TZMA1 secure-vs-unspecified gap and
NSAID != 0 masters.  Open debts: `qemu:U475` (runtime button press
reaches the pin only at the next device callback), `qemu:U476` (timer
callbacks cannot request reset yet), `qemu:U477` (TIM PSC/ARR preload
and UEV not modelled), `qemu:U482` (LPTIM fidelity), `qemu:U483`
(gated login assertion test) and `qemu:U457` (UART/FDCAN clocks).
`qemu:U480` was the D89/D90 docs pass and `qemu:U474` is this docs
pass; `qemu:U375` closes once `qemu:U474` lands.  The boot test uses
test-only icount `shift=4` and single-thread TCG and asserts up to
U-Boot `DRAM: 512 MiB`, no download mode and 0 QMP RESET events; an
ASan+icount Linux boot takes tens of minutes, so long Linux exploration
needs a non-sanitizer build.

## 9. Resolved decisions (DX1-DX12)

All twelve are signed 2026-12-24 as qemu:D65-qemu:D76 and recorded in
`.agents/decisions.md`.

1. **DX1 — view model vs gate devices.** Hybrid: generic views
   (`Machine.add_view`) and link props plus C gate devices for STM32MP1
   runtime filtering (D65, `qemu:D65`).
2. **DX2 — IR link-prop shape.** `DeviceNode.links: Mapping[str, LinkRef]`
   with `LinkRef(view=|memory=|device=)`, modelled on `ClockRef`; string
   `'view:<id>'` accepted as sugar (D66, `qemu:D66`).
3. **DX3 — `-smp`/accel spelling, `max_cpus`, MTTCG default.** Typed
   `cpus=N` -> `-smp cpus=N,maxcpus=N` and `tcg_thread` ->
   `-accel tcg,thread=`, generic `max_cpus`, MTTCG auto, hotplug deferred
   (D67, `qemu:D67`).
4. **DX4 — firmware-into-view mechanism.** C loader helper on the chosen
   view address space, raw blob addr/offset and ELF load-address offset
   (D68, `qemu:D68`).
5. **DX5 — direct boot via `arm_load_kernel` vs Python.** Python
   `write_rom`, DTB fixups, reset registers and secondary-CPU bring-up
   (D69, `qemu:D69`).  D78 (2026-12-29, user) later adds a DK2
   direct-boot machine variant on the same generic D69 lowering, with
   no new `DirectBoot` schema fields (`qemu:U417`).
   U440 amendment note (2026-12-31, `qemu:U440`): the D69 lowering
   (`Construction._direct_boot`) now also does what `-kernel`'s
   `do_arm_linux_init()` does. It calls `ARMLinuxBootIf.arm_linux_init`
   on every device of the machine's own QOM subtree, through the new
   per-target hook `pyqemu_target_linux_init` in
   `pyqemu/qemu/pyqemu-arm-boot.c` (a no-op in
   `pyqemu-target-nofw.c`). The flag passed is the effective entry,
   `target_el == 3`. The `security_extn && !secure_boot` gate is the
   GIC's own; no board code decides it. A non-secure GIC timer IRQ is
   now delivered (`test_direct_gic_timer_irq`). The pinned-kernel DK2
   direct boot now gets past the old CPU1 stall to the expected rootfs
   panic (`smp: Brought up 1 node, 2 CPUs` ... `VFS: Unable to mount
   root fs`; printk ring from a DDR dump,
   `/tmp/opencode/u440-printk.txt`). Residuals: UART4 never probes on
   that path, so the console stays empty ("unable to open an initial
   console"); devices that a caller's build hook adds after
   `construct_from_ir` returns are not told, just as a `-device`
   created after `arm_load_kernel()` is not.
6. **DX6 — fd vs path handoff and the migration/exec policy for M1.**
   `fd|path` API (memfd now), migration/snapshot refused, execution only
   with an explicit `flush_code` at release (D70, `qemu:D70`).
7. **DX7 — M2 sync semantics.** Event-mirrored state by default plus a
   synchronous blocking proxy for HSEM-like devices (D71, `qemu:D71`).
8. **DX8 — attrs in `link.proto` (a D6 change).** Per-port `Attrs`
   template plus an initiator-side C gate; wire attrs deferred as
   capability `'mem.attrs'/1` (D72, `qemu:D72`).
9. **DX9 — dtc provisioning.** System `dtc` with skip when absent,
   synthetic DTB tests, gated `subprojects/dtc` only if needed (D73,
   `qemu:D73`).
10. **DX10 — boot media and ROM stub.** New SDMMC2 C model (FIFO, IDMA
    single+LLI) with official ST STM32MP15x images, rewritten mask-ROM
    A32 stub at 0 preserving the ST boot API/TAMP/SGI handoff and CPU1
    SMP bring-up, `svd_stub` hooks with fake DDR ready values (D74,
    `qemu:D74`; MP157C-DK2/OP-TEE in the D74 note).
11. **DX11 — multi-core lockstep shift.** `declare(..., cores=N)` shift
    from the total rate `hz*N`; adaptive shift later (D75, `qemu:D75`).
12. **DX12 — MP157 SVD provenance.** Official ST SVD v1.7 (Apache-2.0),
    official ST zip as the chosen source (zip sha256
    `f758a3f2...a6897`, 1257897 bytes; internal member sha256
    `141e7a4f...ed14f`, 5123859 bytes; G10), local gitignored copy, no
    vendoring; pinned in `pyqemu/machines/catalogue.toml` (`ca7fdcaf32`);
    antmicro file is ST v1.6 without a licence (D76, `qemu:D76`).

### W4/W5 review outcomes (2026-12-24, user)

User answers to the W4/W5 plan questions; recorded as dated notes on
D61, D62, D65, D74 and D76 in `.agents/decisions.md`. W4/W5 tasks are
tracked in the todo-mcp store. Later changes are in the 2026-12-25
subsection below.

1. **G1 target.** Board MP157C-DK2; BL32 = OP-TEE; prebuilt ST images
   (exact OpenSTLinux/TF-A release and source still to be
   selected/pinned when the W5 image is chosen). D74 note.  Pinned
   2026-12-28: ST OpenSTLinux Starter Package 7.0.0, catalogue entry
   `stm32mp1-openstlinux`; see the W5 boot image pin subsection below.
2. **G2 ROM stub.** Keep the small rewritten A32 ROM stub for secondary
   CPU bring-up / SMP (source in tree, build rule emits the
   machine-file blob); machine file parses the STM32 header, patches
   CPU0 entry and writes BootAPIContext (cold `boot_action`,
   `auth_status=0x7CFDD351`); CPU1 stub does GICC init + WFI +
   GICC_IAR/EOIR + TAMP magic -> BKP5 (not IFSR), SGI 8 delivered.
   Keeps D74 2(a') so secondary cores boot through TF-A to Linux entry.
3. **G3 eMMC.** Hardware partitions (boot1, boot2, user, RPMB, GPP
   where present) each backed by `file(+offset)`; out-of-file/erased
   reads return 0xFF; writes create sparse holes (Linux) and must not
   extend the file to 4 GiB; no backing file -> temporary/volatile
   in-memory backing plus a volatility warning; RPMB/GPP may be
   separate files or volatile. D74 note.
4. **G4 SDMMC2.** C qdev supporting FIFO, IDMA single-buffer and LLI
   as needed by Linux `mmci-stm32`; correct `STA`/`ICR`/`MASK`
   semantics. D74 note.
5. **G5 C device placement.** Upstreamable `hw/`, not fork-local
   `pyqemu/qemu/`. D65 note.
6. **G6 ETZPC/TZC-400.** Near-real-world with actual faults/denies:
   TZC-400 DDR region filters with violation IRQ + bus error
   (DECERR/SLVERR); ETZPC per-peripheral `DECPROT` driving
   `pyqemu-attrs-gate` deny lines, U361 reset re-drive; spec from
   RM0436/TF-A. D65 note.
7. **G7 svd_stub.** Block list RCC, PWR, TAMP, STGEN, DDRCTRL/PHY,
   SYSCFG, DBGMCU, RSTSCLRR; unlisted peripherals return SVD reset
   values (Renode ApplySVD-style; confirmed 2026-12-24); D74 ready
   values/hooks kept. D74 note.
8. **G8 I2C v2/STPMIC1.** Very minimal behaviour driver like the
   reference Python stub (`VERSION=0x21`, `MAIN_CONTROL`, `BUCK2`,
   `LDO3`, reg `0x33`, last-addressed-register read; C I2C slave,
   I2C4). D74 note.
9. **G9 Python models/M4.** Port BSEC/HSEM/RNG/RTC/IPCC/TAMP in W4;
   M4 second instance after A7 boot, not in W4/W5 first boot. D74
   note.
10. **G10 SVD.** Take the official ST zip for now instead of the
    mirror: `https://www.st.com/resource/en/svd/stm32mp1-svd.zip`.
    Downloaded manually by the user; zip sha256
    `f758a3f2...a6897` (1257897 bytes), internal `STM32MP157x.svd`
    ST v1.7 sha256 `141e7a4f...ed14f` (5123859 bytes, same hash as the
    mirror). Local gitignored copies under `.cache/` plus the seeded
    user cache; metadata pinned in `catalogue.toml` (`ca7fdcaf32`). D76
    note.
11. **G11 static secure map.** Approved 2026-12-24: secure-only at
    reset for ROM/SYSRAM/BKPSRAM/TAMP/BSEC etc., derived from DTS
    `secure-status` + ETZPC reset defaults, recorded in alias/L3
    overrides or DTS `secure-status`. Narrowed 2026-12-25: ROM only
    permanent; the rest gate/TZMA wiring (`qemu:U380`; all assigned
    DECPROT indices gated since `qemu:U383`, `bbfbd607b0`: 80 since D90
    removed the false GPIOZ index 6). D74 note.
12. **G12.** No recorded answer in this review.
13. **G13 boot milestone.** No direct-boot Linux smoke run as the first
    milestone (TF-A/OP-TEE services absent, newer kernels hang); step
    by step from FSBL/TF-A -> OP-TEE -> U-Boot -> Linux. D69 direct
    boot remains the optional machine-definition mode, not the W5
    gate; D78's direct-boot machine variant is separate. D61 note.
14. **G14 provenance wording.** Approved: behaviour from the user's
    private models (D62); TF-A struct layouts as BSD-3 facts; upstream
    Renode MIT models behaviour only, no code; no private names/paths
    in tracked files. D62 note.

### W4 user decisions and confirmations (2026-12-25, user)

Recorded in `.agents/decisions.md` (D5, D44, D61, D62, D65, D72, D74,
D76).  W4 landed commits and the final status are in section 8; the
final W4 additions follow the first six items.

1. **eMMC erased-flash backing (U369, D74/G3).** Per-partition raw
   `file(+offset)` is the source of truth with erase-preserving
   writes: reads past EOF and filesystem-reported holes return `0xFF`;
   writes pre-fill unwritten portions of touched host pages with
   `0xFF` (`qemu_real_host_page_size` read-modify-write), stay sparse
   and never preallocate 4 GiB. Caveat documented
   (`docs/system/devices/emmc.rst`): filesystems without reliable hole
   reporting and pre-existing sparse images can read untouched regions
   as zero.
2. **DECPROT `0b01` (U376, D65/D72).** Expressed with per-direction
   deny inputs on `pyqemu-attrs-gate`: unnamed 0 (deny-secure) and 1
   (deny-nonsecure) deny both directions; named deny-secure-read,
   deny-secure-write, deny-nonsecure-read, deny-nonsecure-write deny
   one direction. All levels are or-ed, reset clears all six (U361
   re-drive by the controller; the ETZPC reset exit re-drives all
   three deny lists), and the direction levels migrate in the
   `pyqemu-attrs-gate/direction` subsection with a `pre_load` clear.
   ETZPC mapping: `deny-secure` -> unnamed 0, `deny-nonsecure-read` /
   `deny-nonsecure-write` -> same-named inputs; U380 wires them.
3. **RCC (G7/D74 amendment).** Kept as a Python peripheral
   (`pyqemu.machines.stm32mp1.Rcc`): register hooks cannot link two
   registers.
4. **SVD-ALTERNATE-UNRESOLVED (U264 amendment).** Confirmed: an
   `alternateRegister` naming no normal-form register stays in the
   normal form with warning `SVD-ALTERNATE-UNRESOLVED` (U368,
   `machine-definition-schema.md` 3.1.1).
5. **G11 narrowed permanent secure map.** Only the boot ROM is a
   permanent secure-only mapping; SYSRAM, BKPSRAM, TAMP, BSEC and the
   ETZPC reset-default secure peripherals move to gate/TZMA wiring
   (`qemu:U380`) and must be openable by firmware; the machine
   docstring does not claim a derivation from ETZPC reset defaults
   (`319cb955ff`).  All assigned DECPROT indices are gated since
   `qemu:U383` (`bbfbd607b0`): 81 then, 80 since D90 (index 6 is
   reserved in RM0436 Table 94; GPIOZ is secured by its `SECCFGR`).
6. **G14 provenance wording** kept unchanged (D62 note).
7. **Python peripherals and virtual time (U373, D5/D44/D62/D71/D74;
   `3a13c1ea19`).** BSEC, HSEM, IPCC, RNG, RTC and TAMP landed as
   Python peripherals with `PeripheralHandle.vtime_ns` /
   `_peripheral_bind(vclock=)`.  TAMP/RTC security follows the hardware
   (RM0436, same IP in RM0441/RM0442): open at backup-domain reset
   except `SMCR` writes, firmware closes them via `SMCR`; BSEC in
   OTP-SECURED mode answers a denied access with APB SLVERR.  RNG uses
   host entropy (`os.urandom`, injectable source; D5 record/replay note:
   no determinism guarantee).  The M4 second instance is later (G9).
8. **ROM stub and BootAPIContext (U374, D74/G2; `7576ad5aef`).** A32
   stub source in tree, blob `build_by_default=false` until W5; CPU1
   GIC/WFI/`GICC_IAR`/`EOIR`/TAMP BKP4 magic `0xCA7FACE1` -> BKP5, SGI
   0+8; STM32 v1 header parse/checksum.  User decision: keep
   `auth_status=0x7CFDD351` per D74/G2 and verify against the pinned
   TF-A/OP-TEE image in W5 (TF-A STM32MP15 spells `AUTH_NO=0`).  The
   160-byte BootAPIContext (D74/G2, private layout) vs public TF-A
   148-byte layout is documented separately; the D68 view loader
   remains W5; signed-image checksum tolerance is a W5 risk.
9. **TZMA/TZC-400 and G11 map (U380, D65/D72/D74; `7a59d81080`).**
   TZMA1 fronts SYSRAM at `0x2FFC0000` with R0SIZE in 4 KiB pages as
   OP-TEE reads it (TF-A sp_min writes pages-1: W5 risk); unspecified
   attrs count as secure on the TZMA ports only (D72 exception);
   `qemu:U383` (`bbfbd607b0`) gates all 81 (80 since D90) assigned
   DECPROT indices with
   `pyqemu-attrs-gate` (13 reset-secure at reset, 12 since D90; 6 memory
   nodes, 72 (71 since D90)
   one-block devices, 3 SVD groups TT_FDCAN/ADC/ETH; subset SVDs skip
   absent targets, synthetic SVD has 20 firewalls, 19 since D90); the
   real `tzc400` is
   wired in front of DDR and answers DECERR until firmware opens its
   filters; TAMP/BSEC have no DECPROT and keep their own register
   security; TZMA1 TLB invalidation is tested.  TT_FDCAN includes the
   SVD-present CCU at 0x44010000 and the FDCAN message RAM
   `0x44011000`+`0x2800` (`qemu:U402`, from `stm32mp157c-dk2.dtb`;
   window `0x4400e000`+`0x6000`, `0x44013800`..`0x44013fff` padding;
   `qemu:U396` closed `690016b215`, strict pinned-SVD gates fail
   closed); the RAM targets BKPSRAM, SRAM1..4 and RETRAM sit behind
   `pyqemu-attrs-iommu` IOMMU ports since `qemu:U395` (user choice B,
   2026-12-28; 6.2, 6.7).
10. **RTC PRER and write rules (U391, D5/D44/D62/D74; `efc6ef50a3`).**
    `ck_spre` derived from `PREDIV_A`/`PREDIV_S`, exact RTCCLK ticks;
    SSR shadow-valid flag (year-2000 calendar, SSR reset 0); two-RTCCLK
    RSF/shadow copy with BYPSHAD re-sync; WPR not re-locked by system
    reset (RM0436 50.3.9); WUTR writable only while `WUTE=0`; PRER
    two-write HAL sequence documented as a simplification; WUCKSEL/WUTR
    wakeup periods; `rtcclk_hz` injection kept for pure tests.
11. **Peripheral timer facility and D44 amendment (U386, D44/D5/D62/
    D71/D74; `158ce870b8`).** One one-shot `QEMU_CLOCK_VIRTUAL` timer
    per peripheral, set/commit semantics like IRQ levels (Python never
    calls QEMU), BQL->GIL boundary, re-entry guard, cancel at reset,
    retire, unrealize and finalize; RTC alarm/wakeup/WUTF driven
    analytically.  U392 (`44f73a364a`): the machine-ready reset keeps a
    pre-reset timer/request (`ops->reset keep_timer`,
    `timer_ready_reset`); `Device.reset` in `build` and later resets
    cancel.  Reset-time IRQ re-drive is closed: `qemu:U388`
    (`d45cb95925`, exit-phase re-drive of every output including low
    lines; attrs-gate deny lines re-assert after reset).
12. **RCC->RTC clock ports (U393, D5/D44/D62/D71/D74;
    `90541e25be`).** Python peripheral `CLOCK_INPUTS`/`CLOCK_OUTPUTS`,
    `set_clock`/`clock_hz`/`clock_changed`, `add_peripheral(clocks=)`
    and IR `ClockRef` lowering; RCC_BDCR RTCSRC write-once until
    VSWRST/backup reset (semantic rule; SVD read-only mark kept),
    RTCCKEN/RTCDIV and LSE/LSI/HSE sources in whole Hz; RTC consumes
    `rtc_ck` dynamically keeping exact phase; at reset the gated clock
    stops calendar/SSR/wakeup/RSF, INITF stays 0, TR/DR/PRER writes are
    refused and no timer is armed; fixed `rtcclk_hz` still overrides
    for pure models.  W5 note: `handoff_boot` does not program
    `RCC_BDCR`, so a boot without TF-A must program RCC first.
13. **Catalogue no-vendoring allowlist (U389, D76; `4154deb23a`).**
    `tests/pyqemu/test_catalogue.py` allows only `catalogue.toml`,
    `meson.build`, `*.py` and `*.S` under `pyqemu/machines`, rejects
    other files/directories and checks allowed files against the pinned
    input sha256s.
14. **Follow-ups (open store nodes).** `qemu:U381` (U368 low nits),
    `U384` (U380 low; item 4 fixed by `U383`), `U385` (U374 low),
    `U390` (timer facility low and U391 low doc nits), `U394` (RCC->RTC
    low: VSWRST write drops other bits, clock range above ~2 GHz doc,
    tuple/list check, WUTWF gated, rtc_hz constants, `_realize` vtime,
    RCC_RDLSICR/RTCDIVR reset and LSI confirmation, VSWRST backup regs,
    DBP/TZCR/LSECSSD, W5 handoff RCC program, MAINTAINERS).  `U395`
    (RAM DECPROT targets behind IOMMU ports, user choice B) is
    implemented (6.2, 6.7).  Closed 2026-12-28: `U378`
    (`317e13f4c8`), `U379` (`3109fb9740`), `U382` (`b7e626c551`), `U388`
    (`d45cb95925`) and `U396` (`690016b215`).  `U383` (all-81 DECPROT
    gates) is closed with `bbfbd607b0`.
15. **W5 risks.** `auth_status` vs TF-A `AUTH_NO=0`, signed-image
    checksum tolerance, D68 view loader, RCC reset-domain/LSI
    confirmations, `handoff_boot` RCC program, TZMA1 `R0SIZE` TF-A
    sp_min pages-1, and (`qemu:U395`) the D72 rule on the RAM IOMMU
    ports: after the reset an attribute-less access (a DMA master that
    sets no attributes, a loader write on a ready machine) is
    non-secure there, so it cannot reach BKPSRAM (`0b00`) nor an SRAM
    the firmware made secure; during the reset hold window the ports
    are open, so ROM blobs (`-device loader,file=`) land in every port
    RAM, BKPSRAM included, at every reset (6.2); a `0b01` RAM executes
    non-secure code through MMIO (slow path, measured in 6.7).  D87
    (2026-12-29) resolves or defers the first five; see the W5 stage-0
    subsection below and section 4.5.

### W5 stage-0 decisions and risk updates (2026-12-29, `qemu:U459`, D87)

User sign-off D87 (`qemu:D87`, recorded in `.agents/decisions.md`):
D1 strict STM32 v1 checksum checking stays (the unsigned FSBL checksum
0x7B21EB passes); D2(a) DK2 `BOOT_CONTEXT` (`boot_interface_selected=1`
SD, `boot_interface_instance=1` SDMMC1) passed by `boot_handoff`, SoC
defaults unchanged; D3 `auth_status=0x7CFDD351` for unsigned images,
signed images assumed valid with no ROM signature verification now,
optional ECDSA verify as debt `qemu:U464`; D4 keep the 160-byte
BootAPIContext with the pinned-BL2 evidence (interface 0/2,
`boot_action` 0x4C, `auth_status` 0x58, partition 0x90); D5(a) keep the
one-shot debug writes for S1, revisit reset-reloaded `Machine.load` by
S4; D6 generic `pyqemu.firmware.MaskRomTarget` (target `'rom'`,
`Dk2Board.rom`, format `'stm32-v1'`) with the SoC adapter in
`stm32mp1_boot`; D7(a) build the ROM stub blob by default when
llvm-mc/llvm-objcopy are found; D8(a) generic SoC `i2c` map for I2C4
with `stpmic1` at 0x33, one model IRQ on EVT SPI 95, ERR SPI 96 debt
`qemu:U465`; D9 pin debug catalogue members `fsbl-elf`, `bl32-elf`,
`uboot-elf`, `bl2-dts`; D10 `qemu:U406` deferred (OP-TEE chain, no
sp_min), RCC_BDCR risk downgraded (TF-A programs it), `qemu:U458`
NSAID-0 expectation recorded from the pinned fw-config.

Risk outcomes (history kept in section 8 and item 15 above):
`auth_status` resolved D3; signed checksum tolerance closed D1; D68 view
loader replaced by D79/D87/D6 `MaskRomTarget`; `handoff_boot` RCC
program downgraded D10; TZMA1 sp_min `R0SIZE` deferred `qemu:U406`; RCC
reset-domain/LSI confirmations remain open; `qemu:U458` gate closed
satisfied 2026-12-31 from `/tmp/opencode/u481-boot.log`.  Work order
in wave `qemu:W67`: S1 `qemu:U460` (stub default, SD context,
`MaskRomTarget`, boot script), S2
`qemu:U461` (I2C4/STPMIC1), S3-S6 as in section 4.5; `qemu:U462` is the
documentation update; `qemu:U463` pins the debug catalogue members;
`qemu:U464` is the signature-verify debt; `qemu:U465` is the I2C4 ERR
IRQ debt.

### W5 S1-S3 landed results and S4 stop point (2026-12-29/30, `qemu:U460`, `U461`, `U463`, `U468`, `U469`, `U470`)

S1 (`qemu:U460`, `b15c2fb94f`), S2 (`qemu:U461`, `e8f003189f`), the
debug pins (`qemu:U463`, `d03a9b6c91`) and S3 (`qemu:U469`,
`0a9ec78be3`; `qemu:U468`/`U469` closed) landed; details, BL2 console
milestones, the ZQ0SR0 ready value and the test-only icount timebase
are in section 4.5.

- The generic `MaskRomTarget` (`'mask-rom'`) with the STM32MP1 adapter
  `Stm32Mp15MaskRom`, DK2 `BOOT_CONTEXT` (SD=1, SDMMC1=1;
  `auth_status=0x7CFDD351` per D74/G2 and D87 D3), `Dk2Board.rom`, the
  stub build default and the S1-S3 opt-in boot test are landed.
- The SoC `i2c` map (`I2cDevice`, `i2c_node`) and DK2 `BOARD_I2C`
  (STPMIC1 at 0x33 on I2C4, EVT SPI 95, DECPROT 5 gate) are landed;
  ERR SPI 96 is `qemu:U465`, EXTI line 24 / runtime GIC delivery is
  `qemu:U466` (S6).
- `DDRPHYC ZQ0SR0 = 0x8000014A` (ZDONE set, ZERR clear) was added to
  the D74 3(a) ready list as an extension by `qemu:U469` (no signed D74
  value changed; `.agents/decisions.md` D74 note of 2026-12-30) because
  pinned BL2 `stm32mp1_ddrphy_init` requires it.
- The opt-in test's `icount='shift=0,sleep=off'` + single-thread TCG
  `cpus=2` is **test-only** (the product default is unchanged); BL2's
  2 s SDMMC FIFO read times out under sanitizer-slowed host time.
- Next stop S4 (`qemu:U470`, original symptom): OP-TEE data abort at
  `0x33806ff0` (Synchronous external abort, pc `0x3002440e`) after
  `Embeds insecure stm32mp_provisioning driver`, then a `Forced system
  reset Panic` loop that did not reset the machine (guest RCC system
  reset appeared unmodelled).  Diagnosed in `qemu:U472` (next
  subsection): the abort is fixed (staged TZC-400 narrow-read fix); the
  active S4 work is TIM15 clock calibration and the generic guest reset
  request under D88.  `qemu:U467` (BL2 `Rev.?`/BSEC) is open;
  `qemu:U406` is deferred.  `qemu:W67` remains in_work for S4+; the
  S1-S3 docs pass was `qemu:U471`.

### W5 S4 diagnosis and D88 decisions (2026-12-30, `qemu:U470`, `qemu:U472`, D88)

User sign-off D88 (`qemu:D88`, recorded in `.agents/decisions.md`):

- **TIM15 calibration: option A.** Model the RCC `tim15` kernel clock
  output (PLL3/APB2DIV/TIMG2PRER path, following the `rtc_ck` clock
  precedent) plus a TIM15 timer peripheral with TI1 input capture (CCR1
  sampled from the configured timer clock and the modelled HSI/CSI
  oscillators; TISEL selects HSI on 7 and CSI on 8, recorded in D88 as
  confirmed against RM0436/SVD — re-check the pinned ST SVD v1.7 when
  implementing `qemu:U472`), truthful and reusable for Linux timers.
- **Guest system reset: option A.** Implement a generic pyqemu guest
  reset-request path (`PeripheralHandle` reset request through a C
  helper calling `qemu_system_reset_request(SHUTDOWN_CAUSE_GUEST_RESET)`,
  or wiring the existing C `gpio-pwr` device) so a guest
  `RCC_MP_GRSTCSETR` write resets the machine; generic, not RCC-specific,
  and tested that a guest RCC write resets the machine.
- **Work order.** `qemu:U472` continues S4 (the TZC-400 narrow-read fix
  is already staged) with TIM15/clock + reset request; `qemu:U473`
  records D88 and the S4 diagnosis.

S4 diagnosis from `qemu:U472` (2026-12-30):

- **TZC-400 narrow-read abort (fixed, staged on `qemu/u472`).** The
  abort at pc `0x3002440e` (VA `0x33806ff0`) was a byte read of TZC-400
  CID0 (`0x5C006FF0`) in `io_read8`/`tzc_read_component_id`; the model
  accepted 4-byte accesses only, so it external-aborted.  The fix makes
  aligned 1/2-byte TZC register reads return the correct byte lanes;
  narrower writes log and return `DECODE_ERROR`;
  `tests/pyqemu/test_tz_gates.py` covers narrow reads and writes.
  After the fix OP-TEE reaches `I/TC: OP-TEE ST profile:
  secure_and_system_services`.
- **TIM15 calibration stop (active work).** OP-TEE stops in clock
  calibration: `stm32_tim_counter_get_value` polls TIM15 (base
  `0x44006000`) `SR.CC1IF` for 500 ms; TIM15 is an SVD register stub,
  returns 0 capture, and `clk-stm32mp1-cal.c:144` panics; under icount
  CNTPCT rose only 2.6M of 12M ticks in 1200 s host.  D88 option A
  supersedes the stub with the RCC `tim15` clock output and TIM15
  input-capture peripheral.
- **Forced-reset loop (active work).** `stm32_reset_system` writes
  `RCC_MP_GRSTCSETR = 1` (+0x404); the RCC stored it without acting on
  it and no guest reset-request API existed.  D88 option A adds the
  generic pyqemu reset request and wires the RCC write to it.
- **Open.** The next S4 stop point after D88 is being explored by
  `qemu:U472`; not yet verified in this documentation pass.

### W5 S4/S5 results and D89/D90 decisions (2026-12-30, `qemu:U472`, D89, D90, `qemu:U480`)

User sign-off D89 (`qemu:D89`, recorded in `.agents/decisions.md`):

- **Button: option A.** Generic board GPIO input/button support; model
  the DK2 USER/STM32Programmer button on GPIOA pin 14 (pinned U-Boot
  DTS `button-user { gpios = <GPIOA 14 0x11>; }`, active-low pull-up)
  released high by default, with a way to assert it; U-Boot skips
  download mode and autoboots.
- **Firmware reload: option A.** Reset-reloaded firmware via
  `Machine.load_data` ROM blobs (`pyqemu_board_load_data`) for the ROM
  stub, FSBL image and BootAPIContext, reloaded at every reset (revisits
  D87 D5(b)); the boot test must detect and prove the guest reset.
- **TISEL.** 7/8 accepted from the pinned OP-TEE DT/PRESCAL evidence
  (HSI 7 -> `hsi_ck`/1024, CSI 8 -> `csi_ck`/128), with the caveat that
  RM0436 was not checked.
- **Work order.** `qemu:U472` continues S4/S5 (worktree `qemu-wt-u472`,
  staged; D90 B1 implemented there since); `qemu:U474`
  and `qemu:U480` are the docs passes.

User sign-off D90 (`qemu:D90`, recorded in `.agents/decisions.md`):
GPIOZ secure-map correction, option B1.  RM0436 §15.6 Table 94 says
ETZPC DECPROT index 6 is **reserved** (not GPIOZ); Table 87 lists GPIOZ
as TrustZone-aware with pin-level security (`GPIOZ_SECCFGR` at
`0x54004030`).  The machine's `gpioz-gate` came from the OP-TEE
header's `STM32MP1_ETZPC_GPIOZ_ID=6` and contradicts the manual; pinned
OP-TEE `st,decprot` omits id 6, so the non-secure Linux GPIOZ read hits
the bogus gate and external-aborts.  B1 work order (next fresh
session): remove the false GPIOZ ETZPC DECPROT 6 / `gpioz-gate` (81 ->
80 gates; `RESET_SECURE` without index 6), model GPIOZ as C
`stm32mp1-gpio` with `SECCFGR` (0x30) per-pin security per RM0436
section 13, update `stm32mp15_etzpc.py`/machine `GATED`, tests, and the
G11/U380/U383 signed-map docs and bring-up notes; then continue
`qemu:U472` to Linux.  Failed ETZPC access is normally a bus error,
while GPIOZ security denial fails silently; ST U-Boot `security_init`
writes `ETZPC_DECPROT0 = GENMASK(25,0)` then `GPIOZ_SECCFGR = 0` and
enables `RCC_MP_AHB5ENSETR` bit 0.  Rejected alternatives: B2 quick
unblock (defer `SECCFGR`); C open DECPROT 6 (index 6 is reserved in
RM0436).

S4/S5 results landed as `62eb9f4b7f` (staged in `qemu-wt-u472`:
24-file diff, branch `qemu/u472`, base `e81da71c56` at sign-off; with
D90 B1 33 files rebased on `cfc67c7318`; details in section 4.5; U481
`d1d790a1e5` follows):

- TZC-400 aligned 1/2-byte reads fixed; narrower writes log and return
  `DECODE_ERROR`; a misaligned halfword read is split into two byte
  reads by the core.
- D88 implemented: RCC `hsi_ck`/`csi_ck`/`tim15_k` outputs (PLL3/MCUDIV/
  APB2DIV/TIMG2PRE, `TIM15EN`) and TIM15 Python `Tim` with TI1 capture
  (TISEL 7/8, exact rational capture; 3342/6684 -> 64 MHz/4 MHz), DIER
  fallback `0x67E7`; PSC/ARR preload/UEV not modelled (`qemu:U477`).
- Generic `PeripheralHandle.request_system_reset()`/
  `system_reset_pending` and `_peripheral_bind(reset_request=...)`
  commit `qemu_system_reset_request(SHUTDOWN_CAUSE_GUEST_RESET)` under
  the BQL only after a normal read/write callback (not reset/unrealize/
  raised; timer callbacks `qemu:U476`); RCC `MPSYSRST` requests reset,
  reads 0 and sets `MPSYSRSTF`.
- Reset-reloaded loading: new `pyqemu_board_load_data` C helper and
  `Machine.load_data`; `rom` `MaskRomTarget` loads inside the
  construction hook only and reloads stub/FSBL/BootAPIContext at every
  reset; `Loaded` semantics unchanged.
- Generic `BoardInputs` (`pyqemu/machines/inputs.py`) and DK2
  `USER_BUTTON` PA14 active-low released-high (`BOARD_INPUTS`); runtime
  press reaches the pin only at the next device callback
  (`qemu:U475`).
- Boot progress: U-Boot autoboots (no download mode), loads env and
  extlinux, then Linux 6.18.37; Linux initializes `pinctrl@50002000`
  (GPIOA..GPIOI) and oopses in `stm32_pmx_get_mode` reading GPIOZ+0x20
  at VA `0xdea4d020` (external abort `0x1008`; stack
  `stm32_gpio_get_direction`/`gpiochip_add_data_with_key`/
  `stm32_gpiolib_register_bank`/`stm32_pctl_probe`), GPIOZ base
  `0x54004000`; cause is the false ETZPC DECPROT 6 gate (D90).
- U481 (`d1d790a1e5`, 2026-12-30): Python `Lptim` peripheral, RCC
  `lptim1_k`..`lptim5_k` outputs (`RCC_LPTIM_GATES`, `LPTIMnEN` gating
  the LSE or LSI `LPTIMxSRC` selects) and DK2 SoC IR wiring of LPTIM1-5;
  the opt-in full-chain boot log `/tmp/opencode/u481-boot.log` reaches
  the serial login prompt (`stm32mp1unknown login: root (automatic
  login)`) at ~319 s guest time with 0 `rcu_preempt` stall lines (was
  23).
- `qemu:U458` closed satisfied 2026-12-31 from the same log: U-Boot
  IDMA (boot.scr 4237 bytes, uImage 9744896 B to DDR `0xc2000040`,
  "Verifying Checksum ... OK"; env saves "Writing to MMC(0)... OK")
  and Linux `mmci-pl18x` mmc0 IDMA (ext4 r/w mounts, resize2fs,
  p8/p9/p11 mounts) reach DDR through TF-A's TZC with unspecified
  attributes (non-secure NSAID 0), with no `IDMATE`/`DECERR`/TZC
  failure.  `qemu:U456` is not triggered; it stays open only for the
  residual TZMA1 secure-vs-unspecified gap and NSAID != 0 masters.
- Boot test: test-only icount `shift=4` and single-thread TCG; asserts
  up to U-Boot `DRAM: 512 MiB`, no download mode, 0 QMP RESET events.
  ASan+icount Linux boot takes tens of minutes; long Linux exploration
  needs a non-sanitizer build.
- Store state: `qemu:U472` landed as `62eb9f4b7f`, U481 as
  `d1d790a1e5`; `qemu:U375` closes once `qemu:U474` lands; `qemu:U468`/
  `U469` closed; `qemu:U470` is the OP-TEE/GPIOZ finding; open debts
  `qemu:U475`/`U476`/`U477`/`U482`/`U483`/`U457`; `qemu:U480` was the
  D89/D90 docs pass and `qemu:U474` is this docs pass.
- Next stop: close `qemu:U474` (this docs pass); then the remaining
  open debts `qemu:U482` (LPTIM fidelity), `qemu:U483` (gated login
  assertion test), `qemu:U457` (UART/FDCAN clocks), `qemu:U475`,
  `qemu:U476` and `qemu:U477`.

### W5 boot image pin (2026-12-28, user)

User choice A for `qemu:U375` (implemented by `qemu:U398`; D22 and D74
notes): the G1 prebuilt images come from the ST OpenSTLinux Starter
Package 7.0.0 for STM32MP1 (archive sha256 `4f70ec44...a09b38`,
1174220502 bytes, Linux 6.18.37, st-image-weston), pinned as the
`firmware` catalogue entry `stm32mp1-openstlinux` with its 18 SD-card
boot-set members and the licence record
`https://wiki.st.com/stm32mpu/wiki/OpenSTLinux_licenses`. W5 loads
the FSBL/FIP/OP-TEE/U-Boot/kernel/DTB/file-system images through
`InputCache.members` (one archive pass for the set) or
`InputCache.member` from the seeded user cache (section 6.3). Still
open for W5: the boot media wiring (SDMMC2/eMMC image layout from the
FlashLayout TSV), the D68 view loader and the W5 risks listed in the
2026-12-25 subsection, item 15, to be checked against this image.

W5 boot media (``qemu:U444``, D81, D84, D86, 2026-12-29): the SD card
is a qcow2 generated through the in-house image API (D86: QEMU's block
layer in the machine process, no external tool;
`pyqemu.media.generate_media`) of
`pyqemu.machines.stm32mp1_media.sdcard_layout`, derived from the pinned
``FlashLayout_sdcard_stm32mp157c-dk2-optee.tsv`` member by the rules of
ST's ``create_sdcard_from_flashlayout.sh`` in the same pinned archive
(sha256 ``ac4e95fe...8279``, MIT; rules and GUID constants read, no
code copied): 12 GPT partitions (``fsbl1`` 0x4400, ``fsbl2`` 0x44400,
``metadata1``/``2`` 0x84400/0xC4400, ``fip-a`` 0x104400, ``fip-b``
0x504400 and ``u-boot-env`` 0x904400 empty, ``bootfs`` 0x984400
(legacy-BIOS-bootable), ``vendorfs`` 0x4984400, ``rootfs`` 0x14384400,
``userfs`` 0x214384400, ``shrink`` 0x314384400 empty to the end) on a
14338 MiB card (the script's ``SDCARD_SIZE`` default; its size rule
asks 14336).  The FIP partitions' type and unique GUIDs match the
pinned FWU metadata v2 (``metadata.bin``: FIP type
``19d5df83-...``, bank 0 ``4fd84c93-...``, bank 1 ``09c54952-...``),
checked at derivation.  The GUIDs ``sgdisk`` would draw at random (disk,
``fsbl1``/``fsbl2``/``u-boot-env``/``shrink``) are name-derived UUIDv5,
so the image is reproducible.  Generated image: 549 MiB of 14 GiB
virtual (about 3 s on tmpfs under ASan, in a machine's hook).  The GPT
of the generated real qcow2, read back through `Image`, passes host
``sfdisk -V`` ("No errors detected") and ``sgdisk -v`` ("No problems
found"), as does the synthetic test card's (reviewer check,
2026-12-29).
``build(sdcard={'generate': {...}})`` (`generate_sdcard`) makes or
reuses it in the hook.
The pinned DTB puts the microSD on SDMMC1 (``mmc@58005000``, SPI 49,
``cd-gpios``); SDMMC2 is the Wi-Fi SDIO (``wifi@1``; D84).  So the DK2
machine maps SDMMC1 as ``stm32mp1-sdmmc`` and ``build(sdcard=...)`` puts
an ``sd-card`` (SDHC at this size) on its ``sd-bus``; card detect is
the PB7 path below (``qemu:U455``).  Boot-chain loading from the card is
U446/W5.

SDMMC1 card detect (``qemu:U455``, U451 option b, 2026-12-29): the
pinned DTB's ``mmc@58005000`` ``cd-gpios = <0x2a 7 0x11>`` is GPIOB
(phandle 0x2a, ``gpio@50003000``) pin 7, ``GPIO_ACTIVE_LOW |
GPIO_PULL_UP`` (PB7; D84's PA7 note was wrong), and RM0436 SDMMC has no
card-detect input or status.  Mechanism, generic first:

- SDBus (``hw/sd/core.c``, ``include/hw/sd/sd.h``): a pl181-style
  ``card-inserted`` output.  ``sdbus_init_card_inserted_gpio(sdbus,
  host)`` makes the named qdev GPIO output ``card-inserted`` on the host
  (``SDBus.card_inserted``); every ``sdbus_set_inserted()`` (the card's
  media change callback, ``sdbus_reparent_card``) drives it, high while
  a card with media is in the slot; ``sdbus_update_card_inserted()``
  re-drives it from ``sdbus_get_inserted()``.  ``stm32mp1-sdmmc`` is a
  3-phase reset device now (hold = the old reset; exit re-drives the
  line, because a GPIO port clears its pin inputs in its hold phase).
  pl181 keeps its own ``card-inserted`` output (unchanged).
- GPIO port: ``stm32mp1-gpio`` (``hw/gpio/stm32l4x5_gpio.c``), the
  STM32MP15 subtype of ``stm32l4x5-gpio`` (class flag ``mp15``): the same
  MODER..BRR (0x00..0x28) and external pin inputs (IDR follows a pin
  driven from outside unless it is a push-pull output), 0x2C (L4 ASCR)
  reserved, read-only HWCFGR10..0/VERR/IPIDR/SIDR at 0x3C8..0x3FC with
  the ST SVD v1.7 values (0x00011240, 0xFF, 0, 0xFFFFFFFF, 0xFFFFFFFF,
  0.., VERR 0x40, IPIDR 0x000F0002, SIDR 0xA3C5DD01), ``mode-reset``
  default 0xFFFFFFFF (all analog; the model treats analog as input, real
  silicon reads 0 in IDR for an analog pin), ``clk`` optional (the RCC
  GPIOxEN gate is not modelled).  GPIOZ ``SECCFGR`` is modelled since
  D90 (``secure-pins``/``seccfgr-reset``, section 4.5).
- IR (``pyqemu.ir.IRQLink``): ``invert: bool = False`` (kw-only), the
  board-level ``qemu_irq_invert`` of QEMU boards (realview wires pl181
  ``card-inserted`` this way).  The lowering wraps the target line with
  ``IRQ._inverted()`` (Cython ``irq_invert``, C
  ``pyqemu_board_irq_invert`` in the shared core): a new TYPE_IRQ whose
  handler drives the target with the inverted level, with a strong,
  read-only QOM link ``target`` on the target line (the reference
  ``Device.destroy`` counts; released when the inverter is finalized),
  raising the target at creation as ``qemu_irq_invert`` does.
- SoC (``pyqemu/machines/stm32mp157.py``): ``soc_ir(card_detect=
  {host: GpioPin(port, pin, active_low)})``; the host declares the IR
  output ``card_inserted`` (``card-inserted[0]``), the named port becomes
  ``gpio_node`` (``stm32mp1-gpio``, MODER/OSPEEDR/PUPDR reset values from
  the SVD, inputs ``pin0``..``pin15``), the link is
  ``sdmmc1_card_detect`` with ``invert=active_low``.  Other GPIO ports
  stay SVD stubs.  A ``card_detect`` host not in ``sdmmc`` is
  ``SchemaError``; a missing host/port is ``SchemaError`` with
  ``strict_gates``, not wired without.
- Board (``stm32mp157c_dk2.py``): ``SDCARD_DETECT = GpioPin('GPIOB', 7,
  active_low=True)``, wired with or without a card.  ``GPIOB_IDR`` bit 7
  reads 0 with a card, 1 for an empty slot or after ``eject``.

Tests: ``tests/qtest/stm32-sdmmc-test.c`` ``card-detect``,
``card-detect-empty``, ``mp15-gpio-registers`` (the qtest machine
latches ``card-inserted`` at 0x58008004 and wires it inverted to PB7 of
an ``stm32mp1-gpio`` at 0x50003000; eject, ``blockdev-change-medium``
and ``system_reset``); ``tests/pyqemu/test_construct.py``
``test_invert_irq_machine`` and ``test_irq_rules`` (generic IR);
``tests/pyqemu/test_media.py`` ``test_dk2_card_detect`` (spawned DK2,
``eject``/``blockdev-insert-medium``/``system_reset`` over QMP, PB7 read
by HMP ``xp``: ``[0, 1, 1, 0, 0]``, empty ``[1, 1]``) and
``test_dk2_ir``; ``test_stm32mp157c_dk2.py`` ``check_plan``.  The
``PRE_U446_DIGESTS`` changed for the ``invert`` field and the card
detect; without both they are the U454 digests (checked).

SDMMC kernel clock (``qemu:U454``, 2026-12-29): ``stm32mp1-sdmmc`` has a
qdev clock input ``kclk`` (same shape as the UART ``clk``/FDCAN
``kclk``).  Connected and stopped, the CPSM and DPSM do not start: a
CMDR write with CPSMEN keeps CPSMEN set and reads ``STA.CPSMACT``, a
DCTRL with DTEN waits, and both run when the clock starts; a system
reset drops them.  Unconnected, the host runs freely (the qtest machine
and bare test devices).  A transfer already running is not stopped by a
later gate.  ``kclk`` migrates in the ``stm32mp1-sdmmc/kclk`` subsection
(only when connected).  The RCC Python peripheral drives
``sdmmc1_k``/``sdmmc2_k`` (`RCC_KERNEL_GATES`, `Rcc.kernel_hz`): pure
gates on ``RCC_MP_AHB6ENSETR``/``CLRR`` (0x218/0x21C) ``SDMMC1EN`` bit
16 / ``SDMMC2EN`` bit 17 (ST SVD v1.7 RCC block, RM0436), at the HSI
64 MHz, the reset ``RCC_SDMMC12CKSELR.SDMMC12SRC`` = 3 (``hsi_ker_ck``,
SVD reset 0x3); later SDMMC12SRC/HSIDIV/PLL writes, the MCU
``RCC_MC_AHB6ENSETR`` enables and SDMMC3 (``RCC_MP_AHB2ENSETR`` bit 16,
SDMMC3SRC reset ``hclk2``) are not modelled.  The SoC wires SDMMC1's
``clock_in={'kclk': ClockRef(device='rcc', output='sdmmc1_k')}``
(`SDMMC_KERNEL_CLOCKS`) through the generic IR ``clock_in``; a board
naming an SDMMC whose RCC gate the SVD lacks is `SchemaError`.  So a
test or script driving SDMMC1 on the DK2 without firmware first sets
``SDMMC1EN`` (`tests/pyqemu/test_media.py` `dk2_kclk_on`), as TF-A and
Linux do.  RM0436 ``SDMMCxEN`` gates the bus (AHB) and kernel clocks
together; the model gates the kernel clock only, so register writes to
a gated host still land.  The input is ``kclk`` like FDCAN's (the UART's
is ``clk``; naming uniformity is debt ``qemu:U457``).  The UART and
FDCAN kernel clocks stay fixed source clocks (`UART_CLOCK`,
`FDCAN_CLOCK`) that do not follow RCC, also ``qemu:U457``.

SDMMC1 IDMA view (``qemu:U453``, 2026-12-29): the host's QOM
``dma-memory`` link is a plain IR link, ``links={'dma-memory':
LinkRef(view=SDMMC_DMA_VIEW)}``, lowered by the generic `construct`
link path (no SDMMC-specific API).  The SoC chooses the view
(`SDMMC_DMA_VIEW` = ``nonsecure``, `sdmmc_node(dma_view=)`): the system
memory every bus master shares (DDR through the TZC-400, SYSRAM through
the TZMA1 port, the DECPROT gates), without the secure-only ROM.  The
IDMA keeps unspecified transaction attributes: the TZMA1 port takes
them as secure, the TZC-400 as non-secure NSAID 0.  Proven on the DK2
(`tests/pyqemu/test_media.py` `test_dk2_sdcard`): a CMD17 by IDMA lands
in SYSRAM; into the DDR it is a DECERR (``IDMATE``) while the TZC gate
keeper is closed, silently dropped (RAZ/WI, ACTION 0) with region 0
secure-only, and lands once region 0 also grants NSAID 0; a CMD24 by
IDMA from the DDR reaches the card.  What ST TF-A programs (review of
``qemu:U453``, ST TF-A ``plat/st/stm32mp1/stm32mp1_fconf_firewall.c``
and ``stm32mp1_security.c``): ``stm32mp1_arch_security_setup`` sets
region 0 to ``TZC_REGION_S_RDWR`` with no NSAID; the later
``stm32mp1_security_setup`` sets region 0 to ``TZC_REGION_S_NONE`` and
opens the non-secure DDR ranges from the DT ``st,mem-firewall``
memory-ranges; ST's stm32mp1 SDMMC driver defaults to ``use_dma=false``
(weak default), so TF-A's own reads use the FIFO.  The NSAID-0 grant
of the test is a test value, not a firmware one.  Whether the IDMA's
unspecified attributes (non-secure NSAID 0 at the TZC, secure at the
TZMA1 port) match what a real firmware's region setup expects is open:
``qemu:U456`` (a per-master ``MemTxAttrs``, requester id/secure, would
be a public device/IR API question for the user).  ``qemu:U458`` is
closed satisfied 2026-12-31 from ``/tmp/opencode/u481-boot.log``
(U-Boot and Linux mmc0 IDMA reach DDR with no ``IDMATE``/``DECERR``/TZC
failure); ``qemu:U456`` is not triggered and stays open only for the
residual TZMA1 secure-vs-unspecified gap and NSAID != 0 masters.

W5 layering and loading (``qemu:U446``, D79, 2026-12-29): the SoC is
`pyqemu/machines/stm32mp157.py` (`soc_ir`), the DK2 board
`pyqemu/machines/stm32mp157c_dk2.py` (`machine_ir` over `soc_ir`,
`construct` -> `Dk2Board`; old names re-exported).  A target script
builds the board in its hook and loads firmware through the board's
targets (`pyqemu/firmware.py`)::

    from pyqemu.machines import stm32mp157c_dk2 as dk2

    def build(m):
        board = dk2.construct(m, console={'kind': 'pty'},
                              sdcard={'generate': {},
                                      'snapshot': True})
        # snapshot: a fresh run; without it the load below persists in
        # the cached generated card, which the D81 manifest still
        # treats as matching (reused as is, guest writes included)
        board.secure.load('bl2.elf', format='elf')   # into SYSRAM
        board.sdcard.load('fip.bin', format='raw', partition='fip-a')

    # or: dk2.construct(m, direct={'kernel': ..., 'dtb': ...})  (D69)

``'secure'``/``'nonsecure'``/``'system'`` are `MemoryTarget`s
(`Machine.load`, reset reload, hook only); ``'sdcard'`` is the
`MediaTarget` of the SDMMC1 card (`Drive.write`, by byte address or GPT
partition name, persistent unless ``snapshot``).  `build(firmware=[...])`
takes the same loads as JSON for `Machine.spawn`.  The real TF-A/FIP
boot through the mask-ROM handoff is still W5 work: `boot_handoff`
exists, and D87/D6 replaces the script-level call with a generic
`MaskRomTarget` (`Dk2Board.rom`, format `'stm32-v1'`, `qemu:U460`;
section 4.5).

## References

- `.agents/decisions.md` — D18-D22 (`pyqemu-adoption-plan.md:328-348`),
  D1, D4, D5, D20, D27, D44; D59-D64 (commit `92dc355783`, signed
  2026-12-23); D65-D76 (signed 2026-12-24, the signed DX1-DX12
  resolutions in store `qemu:D65`-`qemu:D76`) plus the 2026-12-24
  W4/W5 review notes and the 2026-12-25 W4 final-pass notes on D5,
  D44, D61, D62, D65, D72, D74 and D76, plus the 2026-12-27 W55 note
  on D65 (`qemu:U383`, `bbfbd607b0`), D77-D84, D86 and D87 (signed
  2026-12-28 and 2026-12-29), and D88, D89 and D90 (signed 2026-12-30)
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
- W4 machine and device files: `pyqemu/machines/stm32mp157c_dk2.py`,
  `stm32mp1.py`, `stm32mp1_peripherals.py`, `stm32mp1_boot.py`,
  `stm32mp1_rom_stub.S`, `stm32mp15_etzpc.py`, `meson.build`;
  `hw/misc/tzc400.c`, `hw/misc/stm32mp1_etzpc.c`, `hw/sd/stm32-sdmmc.c`,
  `hw/i2c/stm32-i2c-v2.c`, `hw/misc/stpmic1.c`; tests under
  `tests/pyqemu/test_stm32mp157c_*.py`,
  `tests/pyqemu/test_stm32mp1_*.py`, `tests/pyqemu/test_peripheral_*.py`,
  `tests/qtest/stm32-*.c`, `tests/qtest/emmc-partition-test.c`;
  W5 boot-chain S1-S3: `pyqemu/firmware.py`,
  `pyqemu/machines/stm32mp157.py`, `stm32mp157c_dk2.py`,
  `stm32mp1_boot.py`, `meson.build`,
  `tests/pyqemu/test_board_firmware.py`,
  `tests/pyqemu/test_stm32mp1_boot.py`,
  `tests/pyqemu/test_stm32mp1_ostl_boot.py`
- [`.agents/knowledge/INDEX.md`](../INDEX.md) — local documentation index
