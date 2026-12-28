# pyqemu CAN: M_CAN/FDCAN model, cross-process medium and SocketCAN host bridge

Store: qemu:U418 (analysis for qemu:U409) · Epic: E11 · Signed
decision: qemu:D77 · Signed: 2026-12-28, user · Base: `2dde547efd` ·
Date: 2026-12-28.

Status: signed design record — D77, option 1 (recommended package) with
the recommended sub-choices and O3 deferred before stage B; recorded in
`.agents/decisions.md`. Nothing was built or tested when the note was
written; every fact below was read from the cited
files in this tree (or the named host probe) and is marked **O** (read),
**P** (proposal) or **Q** (open). Names `MCAN.cs`, `STM32_FDCAN.cs`,
`STMCAN.cs`, `SocketCANBridge.cs`, `CANHub.cs` refer to the Renode
reference trees at renode `9832d72f` / renode-infrastructure
`59288fb2`; no local path is given because those trees are not in this
worktree. No code lands from this note; the design is signed as D77.

Correction (2026-12-28, U423/U429): the U423 review, the pinned DK2 DTB
and the Linux `m_can` driver corrected the message-RAM offset facts in
sections 1.6, 2.1, 2.4 and 2.5. Both DK2 FDCAN nodes place message RAM
at `0x44011000`; the DTB `bosch,mram-cfg` offsets (CAN1 `0x0`, CAN2
`0x1400`) are software element offsets that the Linux `m_can` driver
writes into SIDFC/RXFnC/TXBC itself. Both DK2 controllers link the
whole shared `fdcan_mram` with `mram-offset` 0; `0x1400` is not a fixed
per-controller `mram-offset`. The signed D77 resolution text in
`.agents/decisions.md` is unchanged.

## When to Use

Before implementing the STM32MP1 FDCAN peripheral and the reusable CAN
layers for the GD32 machine (qemu:U409): the C M_CAN core, the
`can-host-pyqemu-link` backend, the coordinator `CanSegment` and the
SocketCAN bridge. Read
[`stm32mp1-bringup.md`](stm32mp1-bringup.md) for the FDCAN message RAM
(U402) and the DECPROT gate; this note does not repeat it.

## 1. Facts (O)

### 1.1 QEMU CAN bus

- `include/net/can_emu.h`: `qemu_can_frame` holds 64 data bytes plus
  `can_id`/`can_dlc`/`flags`; FD flags `QEMU_CAN_FRMF_BRS` (0x01),
  `ESI` (0x02) and `TYPE_FD` (0x10); per-client `fd_mode` in
  `CanBusClientState`.
- `net/can/can_core.c:104-127` `can_bus_client_send` delivers to peers
  synchronously and in-register; `:117` skips the sender, so a bus
  never loops a frame back to its sender; `:139-143`
  `can_bus_client_set_filters` does nothing and returns 0.
- `can-bus` is a user-creatable QOM object (`TYPE_CAN_BUS`,
  `include/net/can_emu.h:89`), with delete refused
  (`net/can/can_core.c:146-151`).
- No M_CAN model exists in `hw/` or `include/hw`; existing controllers
  are sja1000, flexcan, ctu_can_fd, xlnx-zynqmp-can and
  xlnx-versal-canfd (`hw/net/can/`).

### 1.2 Existing SocketCAN host

- `net/can/can_socketcan.c` already exists (Linux-only by
  `net/can/meson.build`); it installs a main-loop fd handler at `:265`.
- FD is enabled only when the interface MTU is `>= CANFD_MTU` (`:231`);
  there is no "ensure FD" option.
- Error frames are enabled (`:242-244`, `CAN_RAW_ERR_FILTER`
  `0xffffffff`) and passed on as frames.
- A read error (`:102-106`) only warns and returns, leaving the fd
  handler armed — likely spins while the interface is down (not
  verified). Short reads are unchecked. Writes go to a blocking socket
  at `:150`.

### 1.3 QEMU CAN device precedents

- `hw/net/can/flexcan.c:1341-1408` and
  `hw/net/can/xlnx-versal-canfd.c:1914` take the bus as a
  `DEFINE_PROP_LINK` `canbus`; flexcan saves state with vmstate
  (`flexcan.c:1393`).
- `tests/qtest/xlnx-canfd-test.c:290-293` puts two controllers on one
  `can-bus` object.
- Build `qemu-wt-u411-build` has `CONFIG_CAN_BUS=1` and
  `net_can_can_socketcan.c.o` in libsystem (explorer check; not re-run
  here).

### 1.4 pyqemu peripheral constraints

- Python peripheral callbacks hold BQL + GIL and must never call QEMU
  (`pyqemu/peripheral.py:21-31`); no guest RAM/DMA access, one timer,
  not migratable (`pyqemu/qemu/pyqemu-peripheral.c:88`).
- `Device(typename, **props)` sets link props
  (`pyqemu/board.py:1320`; `_link_path` at `:399`).
- No `user_creatable` / complete binding in `pyqemu/qemu/_qemu.pyx`:
  only `object_new` at `:1091`, so no `can-bus` object can be created
  from Python today.

### 1.5 Link and PORT_CAN

- `PORT_CAN = 6` is already reserved as a `port.stream` port
  (`pyqemu/link/link.proto:100`, `pyqemu/link/peer.py:113`,
  `pyqemu/link/wire.py:105`).
- Precedents for a cross-process medium: `EthSegment`
  (`pyqemu/link/coordinator.py:1656` `Coordinator.add_segment`,
  `:2339` class) and the C netdev `net/pyqemu-link.c:1-55` (BQL main
  loop, non-blocking, bounded send buffer plus bottom half).
- `pyqemu-adoption-plan.md:184` lists a CAN cross-process link as a
  gap.

### 1.6 STM32MP1 FDCAN

- Pinned SVD `STM32MP157x.svd`: FDCAN1 at 0x4400E000, 63 registers;
  reset CREL=0x32141218 (M_CAN 3.2.1), ENDN=0x87654321, CCCR=1,
  PSR=0x707; TTCAN registers at 0x100-0x140 and 0x300.
- IRQs: FDCAN1 IT0/IT1 SPI 19/21; FDCAN2 (`derivedFrom` FDCAN1) SPI
  20/22; CCU block has 6 registers.
- `fdcan_mram` is one shared RAM at 0x44011000 size 0x2800
  (`pyqemu/machines/stm32mp157c_dk2.py:303`) behind `GATE_MEMORY`
  (`:354`, TT_FDCAN gate). In the pinned DK2 DTB both FDCAN nodes place
  message RAM at 0x44011000; the `bosch,mram-cfg` offsets (CAN1 0x0,
  CAN2 0x1400) are software element offsets that the Linux `m_can`
  driver writes into SIDFC/RXFnC/TXBC itself. Both DK2 controllers
  therefore link the whole shared RAM with `mram-offset` 0; there is no
  fixed per-controller 0x1400 slice (U423/U429).

### 1.7 Host probe (2026-12-28, explorer)

- Python 3.14.4 has `AF_CAN` and `CAN_RAW_FD_FRAMES`, no
  `CAN_RAW_XL_FRAMES` (7); creating an `AF_CAN` socket succeeds
  (re-checked in this worktree).
- `vcan.ko.zst` is installed in the host module tree but no vcan
  interface exists (`ip link show type vcan` empty).

### 1.8 Renode references (MIT, behaviour only)

- `MCAN.cs` is the Bosch M_CAN with external RAM (`:25`); INIT/CCE
  resets FIFO status (`:137-151`); loopback (`:99, :825-835`); filters
  GFC/SIDFC/XIDFC (`:293-308, :861-936`); Rx FIFO0/1 (`:328-384`); Tx
  event FIFO (`:487-507`); Tx scan over buffers/FIFO/queue
  (`:522-707`).
- `STM32_FDCAN.cs` supports the STM32L5 series only (`:31-37`), so it
  is **not** the MP1 layout. `STMCAN.cs` is bxCAN.
- `SocketCANBridge.cs`: Linux-only (`:31`), vcan0 default (`:27`),
  `ensureFd`/`ensureXl` fail only when asked for (`:151-166`), reader
  thread with 1 s timeout (`:169-233`), paused behaviour drop or
  buffer (`:216-228`). `CANHub.cs` has a loopback option (`:25, :118`).
- Renode docs: XL frames received but not forwarded; docs warn about
  network cycles.

### 1.9 GD32

- Web evidence (GigaDevice migration guide doc 456) says GD32H73x/75x
  CAN is a new "flexible mailbox" design, not M_CAN; F-series CAN is
  bxCAN-like. Unverified: no GD32 docs on hand (D61). GD32 would reuse
  the bus/host/segment layers, not the M_CAN core, unless confirmed
  otherwise.

## 2. Proposal (P)

### 2.1 Model placement (open decision O1)

**Recommend (a):** a C qdev M_CAN core in `hw/net/can/` (upstreamable)
plus a thin STM32 FDCAN wrapper, per D62's hot-peripheral rule. The
core reaches the shared RAM through a `link<MemoryRegion>` `mram` plus
`mram-offset` (the offset in `mram` of message RAM address 0, the
address SIDFC.FLSSA/RXFnC/TXBC count from; an AddressSpace, like a bus
master), a `link<can-bus>` `canbus`, 2 IRQs, a kernel clock input and
vmstate. `mram-offset` is used only if a controller's view of the RAM
starts mid-region; both DK2 controllers use 0.

Rejected: (b) Python peripheral — needs Python-owned message RAM and
re-wiring of U402 for both controllers, a new frame-port facility in C
and Cython, one Python call per word, and has no migration; (c)
regblock + hooks — no frame or DMA path.

### 2.2 Frame medium (open decision O3 for encoding)

**Recommend:** QEMU's C `CanBusState` inside each process. Across
processes, a new C `can-host-pyqemu-link` on `PORT_CAN` modelled on
`net/pyqemu-link.c`, plus a coordinator `CanSegment` like `EthSegment`
(P2 placement, works with lockstep).

- TX path: `TXBAR` write on the vCPU under BQL -> `can_bus_client_send`
  -> peers queue without blocking.
- Host RX -> main-loop fd/chardev handler takes BQL -> model writes the
  message RAM and raises the IRQ.
- No GIL and no Python on the frame path.
- All state per device/bus object; unrealize removes the client; reset
  empties FIFOs and keeps bus membership.

Rejected: a Python thread in the child posting frames (breaks D4/D44
and the BQL->GIL lock order).

MVP scope: CREL/ENDN; CCCR INIT/CCE handshake incl. NISO readback;
DBTP/NBTP/TDCR stored only; TEST.LBCK and CCCR.MON loopback inside the
model (the bus has no self-loopback); Rx FIFO0/1 blocking and
overwrite modes, watermark, lost; dedicated Rx buffers with NDAT1/2;
Tx buffers + FIFO/queue (TXBAR/TXBCR/TXBTO/TXBCF/TXFQS); Tx event
FIFO; std/ext filters (range, dual, classic, XIDAM, HPMS); IR/IE/ILS/ILE
on 2 lines; TSCV from the virtual clock; FD frames gated by
FDOE/BRSE. Stubbed (`LOG_UNIMP` or SVD reset values): TTCAN, CCU, RWD,
TOCC, bit timing, error counters, bus-off, PXHD.

### 2.3 SocketCAN bridge (open decisions O2, O8, O9)

**Recommend stage A first** (single-instance bring-up): the existing C
`can-host-socketcan` in the child with fixes — ensure-fd, interface-down
state, error-frame filter, short reads, non-blocking write. **Then
stage B:** a Python stdlib `AF_CAN` bridge in the coordinator attached to
a `CanSegment` (no new dependency, injectable socket factory, vtime
stamps).

Semantics: `if` default `vcan0`; classical max 15 data bytes;
`ensure_fd` tries FD and fails only when ensured; XL never enabled,
`ensure_xl` rejected; error frames dropped by default; `recv_own` off;
`ENETDOWN` -> DOWN state, log once, retry; `ENODEV` -> closed;
`socketcan_available()` probe; error at validate time on non-Linux; one
bridge per ifname per segment (Renode network-cycle warning).

### 2.4 Public API proposal (open decisions O12, O10, O7, O11)

- `Machine.add_can_bus(name) -> CanBus` (new user-creatable object
  binding).
- `Device('stm32mp1-fdcan', canbus=bus, mram=region, **{'mram-offset': 0})`:
  both DK2 controllers link the whole shared message RAM with
  `mram-offset` 0; the `bosch,mram-cfg` element offsets (CAN1 0x0,
  CAN2 0x1400) are guest-programmed into SIDFC/RXFnC/TXBC by the
  driver.
- `Machine.add_can_host(bus, 'socketcan', ifname=, ensure_fd=)`.
- `Coordinator.add_can_segment(name).attach(peer, port)` /
  `.attach_socketcan(...)`.
- IR: a typed `LinkRef` `canbus` (D66) plus a `CanBusNode` with an
  optional host spec; spawn overrides (`can={'fdcan1': 'vcan0'}`).
- GD32 reuses the bus/host/segment/bridge layers; M_CAN core reuse only
  if GD32's CAN IP is M_CAN (evidence says no).

### 2.5 Tests

- qtest-style reset values from the SVD; INIT/CCE; filter matrix; FIFO
  wrap and lost; Tx event FIFO; IRQ line select; LBCK.
- DK2 FDCAN1<->FDCAN2 on one can-bus. Two-child `CanSegment` test.
- `stm32mp1-fdcan-test` uses `mram-offset` 0 for both controllers by
  default and exercises a nonzero value only in its
  `fdcan2-mram-offset=0x1400` property subtest
  (`hw/arm/stm32mp1-fdcan-test.c:9-11`,
  `tests/qtest/stm32-fdcan-test.c:1031-1068`).
- Bridge: fake socket plus struct golden tests (`'=IB3x8s'` and
  `'=IBBxx64s'`); optional real vcan test skipped unless `vcan0` exists
  (never sudo). ASan/UBSan build; checkpatch.

## 3. Provenance (G14/D62 wording)

"upstream Renode MIT models (MCAN.cs, MCAN_Structures.cs,
SocketCANBridge.cs, CANHub.cs; renode-infrastructure 59288fb2) are
behaviour references only, no code is copied". Primary specs: Bosch
M_CAN 3.2.1 manual, RM0436 FDCAN chapter, Linux `m_can` driver
behaviour. `STM32_FDCAN.cs` is cited only as not applicable (L5 only).

## 4. Cost estimate

M_CAN C core + STM32 wrapper ~1.5-2k LoC; M_CAN qtest ~600 LoC;
`can-host-pyqemu-link` ~700 LoC; `CanSegment` + Python bridge ~600
lines Python; object/bus API + Cython ~200 lines + Cython.

## 5. Decisions (signed D77; O3 deferred before stage B; O7 GD32A4xx CAN IP unverified)

| Id | Question | Decision |
|---|---|---|
| O1 | Model placement | C qdev Bosch M_CAN core in `hw/net/can/` plus a thin STM32 FDCAN wrapper (recommended) |
| O2 | Bridge staging | Stage A: existing C `can-host-socketcan` with fixes; stage B: C `can-host-pyqemu-link` on `PORT_CAN` + coordinator `CanSegment` + coordinator Python stdlib `AF_CAN` bridge (recommended) |
| O3 | STREAM_DATA CAN payload encoding on PORT_CAN (D6 convention change) | Deferred to a short sub-decision before stage B; a proposed layout will be put to the user |
| O4 | Tx with no other node on the bus | Virtual ACK success (recommended) |
| O5 | Tx timing | Complete at once (recommended) |
| O6 | Migration | Model migratable, host/link blocks migration (recommended) |
| O7 | GD32 part number and CAN IP | GD32A4xx plus STM32MP1; GD32A4xx CAN IP unverified (the GD32A490 datasheet lists CAN 2.0B, not M_CAN), waits for its pinned manual/SVD |
| O8 | `can_socketcan.c` fixes | Upstream first (recommended) |
| O9 | Host frames while the VM is paused | Deliver (recommended) |
| O10 | DK2 default FDCAN wiring | FDCAN1/FDCAN2 unconnected by default (recommended) |
| O11 | TTCAN | Stubbed (recommended) |
| O12 | New public `Machine` API for user-creatable objects | New public `Machine` CAN API: `add_can_bus`/`add_can_host`, `CanBusNode` + typed `canbus` `LinkRef`, spawn overrides (recommended) |

## References

- [`stm32mp1-bringup.md`](stm32mp1-bringup.md) — FDCAN message RAM and
  DECPROT gate (U402), peripheral layering (D62).
- [`interconnect-protocol.md`](interconnect-protocol.md) — D6 link
  protocol and `port.stream`.
- [`pyqemu-adoption-plan.md`](pyqemu-adoption-plan.md) — CAN
  cross-process gap (line 184).
- [`machine-definition-schema.md`](machine-definition-schema.md) — IR
  links (D66), machine construction.
- [`python-peripheral-api.md`](python-peripheral-api.md) — Python
  peripheral constraints (D4/D44).
- `include/net/can_emu.h`, `net/can/can_core.c`,
  `net/can/can_socketcan.c`, `net/pyqemu-link.c`,
  `hw/net/can/flexcan.c`, `hw/net/can/xlnx-versal-canfd.c`.
