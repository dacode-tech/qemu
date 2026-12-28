# pyqemu CAN: M_CAN/FDCAN model, cross-process medium and SocketCAN host bridge

Store: qemu:U418 (analysis for qemu:U409) · Epic: E11 · Signed
decision: qemu:D77 · Signed: 2026-12-28, user · Base: `2dde547efd` ·
Date: 2026-12-28.

Status (2026-12-29, stages A and B shipped): signed design record —
D77, option 1 (recommended package) with the recommended sub-choices;
O3 was decided 2026-12-28 (see 2.2.1 and the D77 follow-up notes in
`.agents/decisions.md`).  Stage A landed: Bosch M_CAN core + STM32MP1
FDCAN wrapper + qtest (`d4ededd02e`, `bc2453063d`),
`can-host-socketcan` ensure-fd/error-frames/down-retry/non-blocking/
connected-guard hardening (`077b86a1aa`, `9f285b5d9f`), and the pyqemu
CAN API/IR/overrides + DK2 FDCAN1/FDCAN2 wiring (`c67541b6fb`,
`64432707fd`).  Stage B (`qemu:U426`) landed 2026-12-29:
`can-host-pyqemu-link` + PORT_CAN frame codec (`9894203733`), CAN
segments + SocketCAN bridge (`d732b382d9`), end-to-end test
(`26949a5e5a`); the user signed off the U426 defaults on 2026-12-29
(see the D77 follow-up note in `.agents/decisions.md`).

The facts in section 1 are kept as the historical pre-implementation
reading of this tree (or the named host probe) and are marked **O**
(read at note time), **P** (proposal) or **Q** (open); where code now
exists, sections 2.2-2.5 and this status note record the shipped names.
Names `MCAN.cs`, `STM32_FDCAN.cs`, `STMCAN.cs`, `SocketCANBridge.cs`,
`CANHub.cs` refer to the Renode reference trees at renode `9832d72f` /
renode-infrastructure `59288fb2`; no local path is given because those
trees are not in this worktree.  The design is signed as D77.

Correction (2026-12-28, U423/U429): the U423 review, the pinned DK2 DTB
and the Linux `m_can` driver corrected the message-RAM offset facts in
sections 1.6, 2.1, 2.4 and 2.5. Both DK2 FDCAN nodes place message RAM
at `0x44011000`; the DTB `bosch,mram-cfg` offsets (CAN1 `0x0`, CAN2
`0x1400`) are software element offsets that the Linux `m_can` driver
writes into SIDFC/RXFnC/TXBC itself. Both DK2 controllers link the
whole shared `fdcan_mram` with `mram-offset` 0; `0x1400` is not a fixed
per-controller `mram-offset`. The signed D77 resolution text in
`.agents/decisions.md` is unchanged.

Status / correction (2026-12-28, shipped): stage A landed in the
commits named above and O3 was signed the same day (2.2.1).  U425's
public API naming is accepted as implemented: `Machine.add_can_bus`/
`add_can_host`, `CanBus`/`CanHost`, `CanHostSpec`, `CanBusNode`,
`MachineIR.can_buses`, `LinkRef.can_bus`, `error_frames`, default host
object id `<bus>-host<N>`, str-override bus id `can-<ifname>`, and
`valid_can_ifname`/`LINK_KINDS` exposed from `pyqemu.ir` (D77 follow-up
note in `.agents/decisions.md`).  Remaining follow-ups: `qemu:U430`
(NBTP/TEST/TTCAN lows), `qemu:U431` (D77 O6 migration blocker for CAN
host/link), `qemu:U432` (pxdgen manifest for
`object_interfaces.h`/`id.h`), `qemu:U433` (this docs update) and stage
B `qemu:U426`.

Status note (2026-12-29, stage B shipped): `qemu:U426` stage B shipped
(`9894203733`, `d732b382d9`, `26949a5e5a`) and the user signed off the
U426 defaults on 2026-12-29: QAPI `can-host-pyqemu-link` +
`CanHostPyqemuLinkProperties` (feature `unstable`, `CONFIG_PYQEMU_LINK`,
no `x-` prefix, late creation in `system/vl.c` after `-chardev`, the
rng-egd pattern); export `CanSegment`/`SocketCanBridge`/`CanFrame` from
`pyqemu.link` (`qemu:U436`); O3 send-side RTR/error normalization to
length 0 with zero data, so error-frame detail bytes are dropped on the
wire and `error_frames=True` passes only the ERR class bits in
`can_id`.  `qemu:U431` (the O6 migration blocker) shipped `3bbda25ffc`
and `qemu:U433` (docs update) shipped `ea0c9aa4b9`.  Stage B
follow-ups: `qemu:U434` (U431 lows), `qemu:U435`
(`can-host-pyqemu-link` duplicates ~500-600 lines of the
`net/pyqemu-link.c` session engine), `qemu:U436` (export the classes
from `pyqemu.link`); `qemu:U430` and `qemu:U432` remain filed.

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
- Stage B uses this reserved port (shipped 2026-12-29): the C
  `can-host-pyqemu-link` and Python `pyqemu.link.coordinator.CanSegment`
  carry one 72-byte O3 frame per `STREAM_DATA` on `PORT_CAN`.  The C
  session engine follows `net/pyqemu-link.c` rule for rule and
  duplicates ~500-600 lines of it (`qemu:U435`).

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
- Shipped DK2 wiring (2026-12-28, U423/U425; `d4ededd02e`,
  `64432707fd`): FDCAN1/FDCAN2 are `stm32mp1-fdcan` qom devices at
  `0x4400E000`/`0x4400F000` (0x400 each), IRQ outputs `it0`/`it1` to
  GIC SPIs 19/21 and 20/22, TTCAN on FDCAN1 only, both linking the
  whole `fdcan_mram` behind the TT_FDCAN gate with `mram-offset` 0, and
  `kclk` wired to a fixed 24 MHz HSE source clock (the RCC_FDCANCKSELR
  reset; it does not follow FDCANSRC writes yet).  They are unconnected
  by default (O10).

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

### 2.2 Frame medium (O3 signed 2026-12-28)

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

**Shipped (2026-12-29, O2 stage B; `9894203733`, `d732b382d9`,
`26949a5e5a`):** `can-host-pyqemu-link` is a QOM `can-host` object
(`net/can/can_pyqemu_link.c`, frame codec in
`net/can/can_pyqemu_link_frame.c`) with the inherited `canbus`
`link<can-bus>` property and a chardev-backed D6 session on `PORT_CAN`
(a socket or fd chardev; `PORT_CAN` already reserved in
`pyqemu/link/link.proto:100`): one 72-byte O3 frame per STREAM_DATA, a
bounded non-blocking TX queue drained by a bottom half, a migration
blocker (O6) added on connect and removed on failure/disconnect/
finalize, and read-only status counters.  The session engine duplicates
~500-600 lines of `net/pyqemu-link.c` (`qemu:U435`).

MVP scope: CREL/ENDN; CCCR INIT/CCE handshake incl. NISO readback;
DBTP/NBTP/TDCR stored only; TEST.LBCK and CCCR.MON loopback inside the
model (the bus has no self-loopback); Rx FIFO0/1 blocking and
overwrite modes, watermark, lost; dedicated Rx buffers with NDAT1/2;
Tx buffers + FIFO/queue (TXBAR/TXBCR/TXBTO/TXBCF/TXFQS); Tx event
FIFO; std/ext filters (range, dual, classic, XIDAM, HPMS); IR/IE/ILS/ILE
on 2 lines; TSCV from the virtual clock; FD frames gated by
FDOE/BRSE. Stubbed (`LOG_UNIMP` or SVD reset values): TTCAN, CCU, RWD,
TOCC, bit timing, error counters, bus-off, PXHD.

#### 2.2.1 O3 — STREAM_DATA CAN payload on PORT_CAN (signed 2026-12-28)

D6 convention change, decided 2026-12-28 by the user (D77 follow-up).
The payload in `STREAM_DATA` on `PORT_CAN` is the fixed 72-byte
little-endian frame, identical to QEMU's `qemu_can_frame` / SocketCAN
`canfd_frame`:

| Offset | Size | Field | Meaning |
|---|---|---|---|
| 0 | 4 | `can_id` (u32 LE) | bits 0-28 id, 29 ERR, 30 RTR, 31 EFF |
| 4 | 1 | `length` (u8) | 0..8 classical CAN, 0..64 CAN FD; 0 for RTR/error |
| 5 | 1 | `flags` (u8) | 0x01 BRS, 0x02 ESI, 0x10 TYPE_FD |
| 6 | 2 | reserved | zero |
| 8 | 64 | `data[64]` | zero-padded |

Receiver validation (reject as D6 `ERR_MALFORMED`): payload length not
equal to 72; `length` > 8 without TYPE_FD or > 64 with TYPE_FD; any
unknown flag bit.  Classical CAN (max 8 data bytes) and CAN FD (max 64)
pass.  J2534/ISO-TP diagnostic traffic rides as sequences of individual
CAN/CAN-FD frames (multi-frame reassembly happens above the bridge).
CAN XL (up to 2048 bytes) is out of scope: never enabled, `ensure_xl`
rejected; a future XL encoding would be a new convention.

Shipped wire facts (2026-12-29): the 72-byte payload is little-endian
on the wire whatever the host, while the SocketCAN kernel structs
(`can_frame` 16 bytes, `canfd_frame` 72 bytes) are host byte order and
are converted at the bridge (`pyqemu.link.can.to_kernel`/`from_kernel`).
The C codec (`net/can/can_pyqemu_link_frame.c`) and Python codec
(`pyqemu/link/can.py`) are checked against the same golden bytes.  On
send an RTR or error frame is normalized to length 0 and zero data
(`can_pql_frame_encode`, `encode`); a receiver is lenient and does not
check this.  Error-frame detail bytes are therefore dropped on the
wire; with `error_frames=True` only the ERR class bits in `can_id`
(bits 0-28) survive.  A CAN FD length need not be a DLC size: any 0..64
is carried as is.

### 2.3 SocketCAN bridge (O2/O8/O9 signed; stages A and B shipped)

**Stage A shipped** (2026-12-28; `077b86a1aa`, `9f285b5d9f`): the
existing C `can-host-socketcan` in the child with fixes — ensure-fd,
interface-down state, error-frame filter, short reads, non-blocking
write, connected-guard on properties, down-retry.  **Stage B shipped**
(2026-12-29; `9894203733`, `d732b382d9`, `26949a5e5a`): a C
`can-host-pyqemu-link` on `PORT_CAN` plus a Python stdlib `AF_CAN`
bridge (`pyqemu.link.can.SocketCanBridge`) in the coordinator attached
to a `CanSegment` (no new dependency, injectable socket factory, vtime
stamps).

Shipped SocketCAN semantics: `Machine.add_can_host(bus, 'socketcan',
ifname='vcan0', ensure_fd=False, error_frames=False, name=None)` makes
a `can-host-socketcan` object; `ifname` defaults to `vcan0`, the host
fd closes at `Machine.close`/`qemu_cleanup`, one bridge per host
`ifname` per machine (a second is a ValueError at hook time; the IR
also currently allows one bus per host ifname across the machine),
non-Linux raises RuntimeError; a QEMU-side open failure is the
extension's `QEMUError` and poisons the construction (D26).  `ensure_fd`
tries FD and fails only when ensured; `error_frames` passes host error
frames to the bus and defaults to False (not requested, any received
error frame dropped); classical max 8 data bytes / FD max 64; XL never
enabled, `ensure_xl` rejected; `recv_own` off; `ENETDOWN` -> down
state, log once, retry when the interface returns; `ENODEV` -> closed;
short-read validation.  State is per machine (`Machine._can`).

Coordinator SocketCAN bridge semantics as shipped (2026-12-29; stage
B): `SocketCanBridge` joins a Linux SocketCAN interface (default
`vcan0`) to a `CanSegment` using only the Python standard library
(`socket.AF_CAN`, `CAN_RAW`, `CAN_RAW_FD_FRAMES`); it lives in the
coordinator process, never in a QEMU child, and is made by
`CanSegment.attach_socketcan`.  Classical 16-byte `can_frame` and,
once FD is enabled, 72-byte `canfd_frame` pass both ways; FD is tried
when the interface MTU allows it and `ensure_fd` makes failure an
error (else FD frames toward the host are dropped and counted).  CAN
XL is never enabled: `ensure_xl=True` is rejected and any unknown-size
read is dropped and counted.  Error frames are dropped by default
(`error_frames=False` leaves the kernel error filter at 0 and any
error frame read is dropped); `recv_own_msgs` stays off.  On `ENETDOWN`
the bridge keeps its socket and enters state `down` (logged once per
episode, frames toward the host dropped and counted), probes `IFF_UP`
every `retry_s` (or on a frame/trial write) and logs once on returning
`up`; writes are non-blocking (`EAGAIN`/`ENOBUFS` dropped and counted).
`ENODEV`/`ENXIO` close the bridge for good (state `closed`, `on_closed`
drops it from the segment so the interface name can be attached
again).  One bridge per interface name per segment (a second raises
`ValueError`); another segment bridging the same interface is logged
as a potential frame loop.  Host frames are forwarded whatever the
guests' run state (O9) and stamped with the coordinator clock (master
time under lockstep).  The reader thread runs in the coordinator
process with a timeout so `close` returns promptly; `status()` reports
`ifname`, `state`, `fd_mode`, `error_frames` and counters.  The live
`vcan0` bridge test skips unless the interface exists and is `IFF_UP`
(never created by the test).

### 2.4 Public API (O12/O10/O7/O11 signed; U425 naming accepted 2026-12-28, shipped)

Shipped in `c67541b6fb` (API/IR/overrides) and `64432707fd` (DK2
wiring); U425's naming accepted as implemented:

- `Machine.add_can_bus(name) -> CanBus` — creates the user-creatable
  `can-bus` object `/objects/<name>`; `CanBus` is the wrapper.
- `Machine.add_can_host(bus, 'socketcan', ifname=..., ensure_fd=...,
  error_frames=...)` — creates the `can-host-socketcan` object, returns
  `CanHost`; default host object id `<bus>-host<N>`; `error_frames`
  default False.  Per-machine `_can` state, D26 poison on a QEMU-side
  open failure (see 2.3).
- `Device('stm32mp1-fdcan', canbus=bus, mram=region, **{'mram-offset': 0})`:
  both DK2 controllers link the whole shared message RAM with
  `mram-offset` 0; the `bosch,mram-cfg` element offsets (CAN1 0x0,
  CAN2 0x1400) are guest-programmed into SIDFC/RXFnC/TXBC by the
  driver.  DK2 wiring: FDCAN1/FDCAN2 are `stm32mp1-fdcan` qom devices
  at `0x4400E000`/`0x4400F000` (0x400), IRQ outputs `it0`/`it1` to GIC
  SPIs 19/21 and 20/22, TTCAN on FDCAN1 only, both link the whole
  `fdcan_mram` behind the TT_FDCAN gate with `mram-offset` 0, `kclk`
  wired to a fixed 24 MHz HSE clock (RCC_FDCANCKSELR reset; does not
  follow FDCANSRC writes yet), unconnected by default (O10).
- IR: `LinkRef.can_bus` (a `CanBusNode` id, D66) and `MachineIR.
  can_buses`; `CanBusNode(id, host=CanHostSpec(...))`; `CanHostSpec`
  (`ifname='vcan0'`, `kind='socketcan'`, `ensure_fd=False`,
  `error_frames=False`); overrides `can_buses` section; spawn override
  `can={...}` (`pyqemu.overrides.can_overrides`): str value
  `'vcan0'` -> bus id `can-<ifname>` with a `CanHostSpec`, mapping
  `{'bus': ..., 'ifname': ..., 'ensure_fd': ..., 'error_frames': ...}`,
  or None to leave a controller unconnected.  `valid_can_ifname` and
  `LINK_KINDS` are exposed from `pyqemu.ir`.  The IR currently allows
  one bus per host ifname across the machine.
- Stage B shipped (2026-12-29, `9894203733`, `d732b382d9`,
  `26949a5e5a`):
  - `Coordinator.add_can_segment(name, **options) -> CanSegment`
    (`options`: `max_buffer_frames`, `max_buffer_bytes`); CAN segment
    names share the Ethernet segment namespace.
  - `CanSegment.attach(peer_id, port) -> int` attaches the peer's `can`
    port (before the peer connects, as `EthSegment`) and returns the
    segment port index.
  - `CanSegment.attach_socketcan(ifname='vcan0', ensure_fd=False,
    ensure_xl=False, error_frames=False, retry_s=1.0,
    socket_factory=None, mtu_probe=None, link_probe=None,
    start=True) -> SocketCanBridge`.
  - `pyqemu.link.can`: `CanFrame` (NamedTuple `can_id`, `data`,
    `flags`), `encode`/`decode`/`check`, `CanFrameError`, and
    `SocketCanBridge`; `pyqemu.link.coordinator.CanSegment`.  The
    2026-12-29 sign-off requires `CanSegment`, `SocketCanBridge` and
    `CanFrame` to be exported from `pyqemu.link` (follow-up
    `qemu:U436`; currently the classes live in those modules and are
    not re-exported from `pyqemu.link`).
  - QAPI user-creatable `can-host-pyqemu-link` +
    `CanHostPyqemuLinkProperties` (ObjectType member with feature
    `unstable`, `CONFIG_PYQEMU_LINK`, no `x-` prefix), created late in
    `system/vl.c` after `-chardev` (the rng-egd pattern).  Properties:
    inherited `canbus` (`link<can-bus>`), `chardev`, `peer-id`, `port`
    (default `"can"`), `auth` (`none`/`tls`/`token`), `token-secret`,
    `heartbeat-ms` (default 1000, 0 disables), and read-only `status`.
    `status` reports the session state and counters as one string with
    the `x-pyqemu-link` netdev keys: `state`, `sessions`, `port_id`,
    `tx`, `tx_drop`, `rx`, `rx_drop`, `malformed`, `late`,
    `max_late_ns`, `ping`, `pong`, `err_tx`, `dup`, `time_drop`,
    `unmatched`, `reset`, `queued`, and optional `reason`.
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
- Stage B shipped tests (2026-12-29): C frame codec unit test
  `tests/unit/test-can-pyqemu-link-frame.c`; Python codec, fake-socket,
  segment, teardown and two-child tests in `tests/pyqemu/test_can_link.py`
  (the real `vcan0` test skips unless the interface exists and is
  `IFF_UP`, `:1118-1146`); end-to-end `tests/pyqemu/test_can_link_qemu.py`
  (two `can-host-pyqemu-link` objects on one `can-bus` with stub
  coordinator peers over two `CanSegment`s while the VM is paused:
  options/chardev lookup, QAPI late creation, handshake,
  classical/FD/RTR/extended frames both ways, O3 malformed drops,
  migration blocker, teardown and TX backpressure).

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

## 5. Decisions (signed D77; O3 decided 2026-12-28; O7 GD32A4xx CAN IP unverified)

| Id | Question | Decision |
|---|---|---|
| O1 | Model placement | C qdev Bosch M_CAN core in `hw/net/can/` plus a thin STM32 FDCAN wrapper (recommended); shipped stage A (`d4ededd02e`, `bc2453063d`) |
| O2 | Bridge staging | Stage A: existing C `can-host-socketcan` with fixes; stage B: C `can-host-pyqemu-link` on `PORT_CAN` + coordinator `CanSegment` + coordinator Python stdlib `AF_CAN` bridge (recommended).  Stage A shipped (`077b86a1aa`, `9f285b5d9f`); stage B shipped (`9894203733`, `d732b382d9`, `26949a5e5a`) |
| O3 | STREAM_DATA CAN payload encoding on PORT_CAN (D6 convention change) | Signed 2026-12-28: fixed 72-byte little-endian `qemu_can_frame`/`canfd_frame` layout with D6 `ERR_MALFORMED` validation (2.2.1); classical (max 8) and CAN FD (max 64) pass, J2534/ISO-TP as sequences of individual frames above the bridge, CAN XL out of scope (`ensure_xl` rejected); shipped 2026-12-29 (`9894203733`, `d732b382d9`): send-side RTR/error normalized to length 0 with zero data (error detail bytes dropped on the wire; `error_frames=True` passes only the ERR class bits in `can_id`), SocketCAN kernel structs converted from/to the little-endian wire at the bridge; D77 follow-up notes in `.agents/decisions.md` |
| O4 | Tx with no other node on the bus | Virtual ACK success (recommended) |
| O5 | Tx timing | Complete at once (recommended) |
| O6 | Migration | Model migratable, host/link blocks migration (recommended); implementation follow-up `qemu:U431` |
| O7 | GD32 part number and CAN IP | GD32A4xx plus STM32MP1; GD32A4xx CAN IP unverified (the GD32A490 datasheet lists CAN 2.0B, not M_CAN), waits for its pinned manual/SVD |
| O8 | `can_socketcan.c` fixes | Upstream first (recommended); fork-side hardening landed (`077b86a1aa`, `9f285b5d9f`) |
| O9 | Host frames while the VM is paused | Deliver (recommended) |
| O10 | DK2 default FDCAN wiring | FDCAN1/FDCAN2 unconnected by default (recommended) |
| O11 | TTCAN | Stubbed (recommended) |
| O12 | New public `Machine` API for user-creatable objects | New public `Machine` CAN API: `add_can_bus`/`add_can_host`, `CanBus`/`CanHost`, `CanHostSpec`, `CanBusNode`, `MachineIR.can_buses`, typed `LinkRef.can_bus`, `error_frames`, spawn overrides; shipped `c67541b6fb`/`64432707fd`, naming accepted by U425 (2026-12-28).  Stage B adds the `can-host-pyqemu-link` QAPI object (`CanHostPyqemuLinkProperties`, feature `unstable`, `CONFIG_PYQEMU_LINK`, no `x-` prefix, late creation in `system/vl.c`), `Coordinator.add_can_segment`, `CanSegment.attach`/`attach_socketcan`, and `CanSegment`/`SocketCanBridge`/`CanFrame` (export from `pyqemu.link` follow-up `qemu:U436`) |

Follow-ups: `qemu:U430` (NBTP/TEST/TTCAN lows; filed), `qemu:U431`
(D77 O6 migration blocker for CAN host/link; shipped `3bbda25ffc`),
`qemu:U432` (pxdgen manifest for `object_interfaces.h`/`id.h`; filed),
`qemu:U433` (CAN docs update; shipped `ea0c9aa4b9`), `qemu:U434` (U431
lows; filed), `qemu:U435` (`can-host-pyqemu-link` duplicates ~500-600
lines of the `net/pyqemu-link.c` session engine; filed), `qemu:U436`
(export `CanSegment`/`SocketCanBridge`/`CanFrame` from `pyqemu.link`;
filed).  Stage B `qemu:U426` shipped (`9894203733`, `d732b382d9`,
`26949a5e5a`).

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
