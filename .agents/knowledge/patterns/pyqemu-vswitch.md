# User-space L2 vSwitch for instance-to-instance networking (U78)

Store: `qemu:U78` (finding) · Epics: E8 (interconnect), touches E9
(Wi-Fi/BT, D7) and E10 (synchronization, D5) · Decisions read: D1,
D5, D6 (R2 amendment), D7, D9, D21, D33 (amended by D52), D46 ·
Decisions signed: D47-D50 (`qemu:D47`-`qemu:D50`, 2026-12-22, user),
D51-D56 (`qemu:D51`-`qemu:D56`, 2026-12-23, user), D57 (`qemu:D57`,
2026-12-23, user; option A1), D58 (`qemu:D58`, 2026-12-23, user) ·
Status:
**evaluation note and the signed decisions; build now in E8**
(section 9; `.agents/decisions.md` D47-D58). Sections 2-7 keep the
evaluated alternatives as context; the chosen options are marked
**D47**. Stage 1 (P3 core + P2 coordinator medium, V0, D-strict) is
built by U326 (landed, `c8dd84f1c8`; section 10) and its spelling is
exported as public API by U330 (D50; landed, `18912e00a8`); P1 and the
D48 `stream_send` `vtime_ns` by U327 (landed, `1c13c3bdf7`; section
11), with `SwitchPeer` exported from `pyqemu.link` by U333 (D58;
section 11; P1 advisory only, D47 open item 2 still open). The
P2 uplink is built by U328 (section 15); its adapter shape (D47 open
item 4) and public names are approved by D93 (`qemu:D93`, 2026-12-31,
user). V1/V2 and pcap are not built. The first `eth` endpoint, E3 (D49,
D51-D56, section 12), is implemented by U329 (landed, `6dff42eda5`;
section 13). D57 (P1 partner DOWN/reconnect/RESET via the
coordinator's per-port RESET notice) is implemented by U334
(section 14).

Reference-tree abbreviations (behavioural references only, D9):

- `$R` = the Renode tree (`/media/2TB/mouse/qemu/renode`, HEAD
  `9832d72f`, MIT, `$R/LICENSE:1`).

**O** marks an observed fact with its citation; **I** marks an
inference or an external fact not checkable in these trees.

## When to use

Before anyone builds instance-to-instance Ethernet in pyqemu: a switch
or hub medium in the L4 composition, an `eth` link endpoint for a QEMU
NIC, a host-network uplink for an emulated segment, or macOS support
for multi-instance networking. The question (user, 2026-12-07): should
pyqemu have its own L2 vSwitch (MAC learning, VLANs, optional uplink)
across instances, instead of or beside QEMU's per-process
`hubport`/`socket` netdevs and host bridges, and where does it sit
relative to D6/E8?

## 1. Framing: three different things

| Thing | Connects | Examples | Privilege |
|---|---|---|---|
| **vSwitch** (this note) | emulated endpoints to each other | a learning switch over E8 `eth` ports | none: loopback, socketpair, Unix socket |
| **QEMU netdev plumbing** | one QEMU NIC to one backend; N-way only inside one process (hub) | `hubport`, `socket`, `stream`, `dgram` | none for the socket kinds |
| **host bridge** | emulated endpoints to the host network stack | TAP/bridge, `user` (slirp), `passt`, vmnet | TAP/vmnet: root, a capability or an entitlement; slirp/passt: none |

- **I** The vSwitch and a host bridge are orthogonal. A vSwitch can
  exist with no host bridge (a closed emulated segment). A host bridge
  can exist with no vSwitch (one QEMU NIC on TAP). An optional vSwitch
  **uplink** is just one more switch port whose far side is a host
  bridge (section 2.6).
- **O** D7 already separates them: the user-space vSwitch (U78) and the
  USB hub (U77) "are separate evaluations; they are not part of the
  first D7 implementation" (`.agents/decisions.md:221-223`).
- **O** The adoption plan already lists "media (switch, UART hub,
  CAN)" as E8 work (`.agents/knowledge/patterns/pyqemu-adoption-plan.md:363`)
  and Wi-Fi/BT as separate L4 media in E9 (`:364`). L4 components
  include "a medium" (`:217`).

## 2. Architecture

### 2.1 What it builds on (observed)

- **O** The E8 wire contract already has an Ethernet port kind:
  `PORT_ETH = 7`, served by capability `port.stream`
  (`pyqemu/link/link.proto:99-101`). `STREAM_DATA` carries "one frame
  per message" for CAN/ETH (`pyqemu/link/link.proto:250-251`;
  `interconnect-protocol.md:189`, `:245`). A payload is 1..128 KiB
  (`pyqemu/link/wire.py:30`); the frame cap is 256 KiB (`:27`).
- **O** `PeerLink.stream_send` sends an Ethernet frame as one event
  and refuses one over the cap (`pyqemu/link/peer.py:653-668`).
  `tests/pyqemu/test_link.py:343` (`test_can_eth`) carries Ethernet
  between two stub peers.
- **O** Topology v0 is a coordinator star with relayed data; every
  peer has one session, to the coordinator
  (`interconnect-protocol.md:295-310`). The composition links are
  **point-to-point**: `Coordinator.connect(peer_a, port_a, peer_b,
  port_b)`, "a port joins one link" (`pyqemu/link/coordinator.py:1418-1433`).
  There is no multipoint link and no medium object today.
- **O** Events are forwarded "as is, with the originator's
  `vtime_ns`" (`pyqemu/link/coordinator.py:17-19`). Each session
  sends through its own bounded queue and writer thread
  (`:27-43`). The per-target check drops an event and counts it when
  the target is over `max_relay`/`max_queue_bytes`
  (`:1829-1858`).
- **O** No QEMU NIC is an `eth` endpoint yet. Since U217 a pyqemu
  child exports only the mmio, irq and gpio ports of its Python
  peripherals (`interconnect-protocol.md:1582`). Stream ports of a
  Python peripheral are not implemented (`:1543-1545`). For stock
  children the note only maps a serial chardev to `uart`, which is
  advisory because a stock chardev carries no virtual timestamp
  (`:330-334`).

### 2.2 Placement

**D47:** build both **P2** (the lockstep-capable placement) and **P1**
(so a foreign switch gets the same treatment as ours), on the shared
**P3** core.
The table keeps the comparison that led to the choice.

All three keep the wire unchanged. A peer sees a point-to-point `eth`
port whose partner happens to be a switch. The switch is not
QEMU-internal in any of them.

| Option | Shape | Hops per frame | Lockstep fit (2.5) | Peer-neutral |
|---|---|---|---|---|
| **P1 switch peer** | the switch is an ordinary link peer (`PYTHON`, or a `FOREIGN` peer such as a Renode switch behind an adapter) with N `eth` ports, each linked point-to-point by `Coordinator.connect` | 4 transport hops (A→coord→switch→coord→B) | poor: the switch is outside the barrier | yes; any peer kind can be the switch |
| **P2 coordinator medium** | a switch object inside the coordinator process; the composition attaches several peers' `eth` ports to it, and the relay forwards through it instead of to one fixed partner | 2 hops (A→coord→B), as today | good: forwarding happens on the source session's reader, ahead of its WAITING | yes on the wire; the medium is coordinator-side Python, not a peer |
| **P3 library only** | a pure-Python forwarding core (MAC table, flooding, VLAN rules, counters) with no transport | n/a | n/a | yes |

- **I** P3 is not an alternative so much as the shared core. P1 and P2
  can both wrap it. A foreign emulator that wants to be the switch
  implements the same rules itself.
- **I** P2 needs a coordinator API for a multipoint segment (the
  spelling is open). It does not need a wire change. It adds L2
  parsing to the coordinator process, which today forwards
  port-agnostically.
- **I** P1 needs a small `PeerLink` change to forward the originator's
  stamp. `stream_send` stamps the sender's own clock today
  (`pyqemu/link/peer.py:667`, via `_req` at `:583-587`). That is a
  public API change: **D48 approves** an optional `vtime_ns`
  parameter (default `None` = sender's own clock); U327 adds it and
  the P1 switch forwards each copy with the originator's stamp
  (section 11).
- **I** P1 still sits outside the lockstep barrier (section 2.5), so
  in clock-synchronized mode the lockstep-safe placement is P2. How P1
  behaves in lockstep is open (section 9); the U327 switch peer is
  advisory only (section 11).

### 2.3 Forwarding model (the P3 core)

- **Learning.** On every frame received on port p, record
  `src MAC → p` (per VLAN if VLAN-aware, section 2.4). Locally
  administered and multicast source MACs: learning a multicast source
  is a fault; drop and count it. **I**
- **Forwarding.** If the destination is a known unicast address, send
  it to that port only, and never back out of the ingress port. If it
  is unknown unicast, broadcast (`ff:ff:ff:ff:ff:ff`) or multicast,
  flood it to every port in the same segment/VLAN except the ingress
  port. v0 has no IGMP/MLD snooping. **I**
- **Table bounds.** Cap the size per segment, with an LRU or aging
  policy. **D47:** aging runs on virtual time in clock-synchronized
  mode (deterministic in lockstep) and on host time in performance
  mode. Port DOWN,
  reconnect (a new session, `interconnect-protocol.md:466`) or a peer
  RESET notice flushes the entries learnt on that port. **I**
- **Monitor ports.** An optional "promiscuous" or mirror port gets a
  copy of everything (capture, test oracles). **I**
- **Behavioural precedent (D9: no code reuse).** Renode's `Switch`
  learns `SourceMAC → sender` after forwarding. It sends a frame with a
  known destination to that interface plus the promiscuous ones, and
  floods it to everyone but the sender otherwise. Delivery is stamped
  with the effective virtual timestamp through the receiving machine's
  time domain. There is no aging and no VLAN (O
  `$R/src/Infrastructure/src/Emulator/Extensions/Tools/Network/Switch.cs:122-157`,
  `:130-132`, `:134`, `:146`, `:154-157`, promiscuous mode `:86-116`;
  `rg -n -i vlan` on the file finds nothing).

### 2.4 VLAN handling

**D47:** the first build is **V0**: 802.1Q tags pass through untouched,
with one learning table. V1 and V2 remain on demand; the table keeps
them as context.

| Option | Semantics | Cost |
|---|---|---|
| V0 none | 802.1Q tags pass through untouched; one learning table | smallest; no isolation inside a segment |
| V1 port-based segments | each port belongs to exactly one segment; segments never exchange frames (equivalent to several independent switches) | small; isolation without tag parsing |
| V2 802.1Q-aware | access ports (untagged, PVID) and trunk ports (tagged, allowed-VID set); tag insert/strip at the edge; per-VLAN learning (IVL) | parses and rewrites guest frames; needs tests for priority tags, VID 0/4095 and Q-in-Q handling |

**I** V1 covers "isolated test networks". V2 is needed only when an
emulated firmware itself speaks 802.1Q (managed-switch or trunk
firmware). QEMU's NIC models expose guest VLAN filter state for
virtio-net in `query-rx-filter` (O `qapi/net.json:1022`, `:1032`).
That state belongs to the guest NIC, not to any QEMU switch: QEMU has
no switch (section 3).

### 2.5 Time, determinism and clock-synchronized mode

- **O** Clock-synchronized mode orders by grant ledger, and
  quantization bounds inter-peer lag (`synchronization-design.md:100`).
  Undeclared peers are "admitted and never claimed" (`:1083`). A CLOCK
  with `max_lateness_ns` over `quantum_ns + 2^shift` **fails the run**
  (`:1102`).
- **O** An event stamped in quantum k is applied before the receiver's
  GRANT k+1, so it is at most one quantum plus one instruction late
  (`interconnect-protocol.md:1248-1250`). That guarantee depends on the
  coordinator reading the event before the source's WAITING. D46: an
  event is applied on receipt (`.agents/decisions.md:775-781`).
- **I** P2 keeps that guarantee. The forwarded copies are queued to the
  target sessions on the source session's reader thread, before that
  reader processes the source's WAITING. Any GRANT to a target goes
  through the same per-target FIFO afterwards (`pyqemu/link/coordinator.py:27-30`).
- **I** P1 breaks it. The barrier closes on the claimed peers'
  WAITINGs. The switch session is a second relay leg outside the
  barrier, so a frame can reach B after GRANT k+1. It then counts late
  by more than a quantum, which can fail a lockstep run. Making the
  switch a declared participant does not fix this by itself: it cannot
  know when it has received every frame for quantum k.
- **I** Determinism inside a quantum: frames from different sources
  arrive on different coordinator reader threads. Learning order and
  so flood-vs-unicast decisions can differ between runs; this is
  visible to monitor ports and to endpoints that see flooded unknown
  unicast. Option D-strict: the medium buffers a quantum's frames and
  forwards them at the barrier, ordered by `(vtime_ns, ingress port
  id)`. That costs one quantum of latency. Option D-loose: forward on
  receipt and accept order nondeterminism within a quantum.
- **D47:** **D-strict** in clock-synchronized mode; forward on receipt
  in performance mode. MAC aging uses virtual time in
  clock-synchronized mode and host time in performance mode
  (section 2.3).
- **I** Under D-strict, a frame stamped in quantum k is delivered at
  barrier k, before GRANT k+1, so it stays inside the one-quantum
  bound above. It is applied at the receiver's barrier instant, which
  is up to one quantum after its stamp and is counted late per D46.
  That stays within the `quantum_ns + 2^shift` run-failure limit
  (`synchronization-design.md:1102`). U326 confirms it with a test,
  also with unequal peer bases once copies are rebased onto the
  receiver's timeline (section 10).
- **I** A host-bridge uplink injects host-time traffic. Any run with
  an active uplink is non-repeatable, as with esp-emu host traffic
  (`pyqemu-adoption-plan.md:202-203` notes the same for esp-emu).
  Uplink ingress is stamped on arrival at the medium's current
  composition time, like late events.
- **I** Performance mode: no barrier. Frames are forwarded on receipt
  and lateness is reported through CLOCK counters only.

### 2.6 Optional uplink

**D47:**

- Linux is the primary target. The uplink uses QEMU's own host
  networking: the `tap`/`bridge` backends.
- slirp (`user`) is used only when the user explicitly asks for it.
- macOS uses vmnet.
- The uplink is off by default, there is at most one per segment, and
  there is no STP.
- passt is not the chosen default.

How the adapter reaches the tap/bridge backend was left open by D47
(section 9, item 4). One option is a QEMU child with `-netdev
tap`/`bridge` joined by `hubport` to a `-netdev stream` that faces the
switch. Another is a coordinator-side adapter holding a passed TAP
fd. **D93** (signed 2026-12-31, user) chose the first: a guest-less
QEMU child owning the host backend, the coordinator holding the
switch end of its `stream` netdev; U328 builds it for P2 (section
15). Either way the privilege stays outside the switch, as
`docs/system/security.rst:263-270` asks: fd passing,
`qemu-bridge-helper` (`qemu-bridge-helper.c:211-229`) or a vmnet
entitlement.

Evaluated adapters (context):

- **I** An uplink is a switch port whose far side is a host bridge
  adapter. It is not a new wire concept. Candidate adapters, all
  outside the switch core:
  - **passt (Linux):** passt's socket mode is what QEMU reaches with
    `-netdev stream,addr.type=unix` (O `docs/system/devices/net.rst:147-160`).
    A uplink adapter could speak the same `u32` big-endian
    length-prefixed framing (O `net/stream_data.c:34`) to a passt
    socket. passt is unprivileged (O `docs/system/devices/net.rst:88-91`).
  - **a QEMU uplink child:** `-netdev user` (slirp) joined by a
    `hubport` hub to a `-netdev stream` that faces the adapter, under
    a machine with no guest. This is unverified; it needs a test
    before it is relied on. It would give an unprivileged NAT uplink
    on macOS without a new dependency.
  - **TAP / vmnet:** privileged (section 4); the adapter needs the
    fd or entitlement, the switch does not.
- **I** Uplink rules: at most one uplink per segment (there is no STP,
  so two uplinks to one host L2 segment loop); the uplink is off by
  default; it is the only port that can reach host networks.

### 2.7 Backpressure, deadlines and faults (E8 section 10)

- **O** STREAM_DATA is an event: it never draws an ERROR, and an
  unroutable or over-limit one is dropped and counted
  (`interconnect-protocol.md:577-580`; `pyqemu/link/coordinator.py:1829-1858`).
  Deadlines apply to requests only (`interconnect-protocol.md:251-252`).
- **I** That matches switch semantics: congestion drops frames. The
  check is per target, so a slow port loses only its own copy of a
  flood. A flood multiplies queue load by the number of segment
  ports; count flood drops separately.
- **O** Link DOWN in advisory mode detaches the port and the run goes
  on; in lockstep it is fatal (`interconnect-protocol.md:464-465`).
- **I** Switch-specific failures: P1 switch peer DOWN = every port of
  the segment down (a fatal run in lockstep). The P2 medium shares the
  coordinator's fate, which is already a single point of failure. A
  port DOWN or reconnect flushes that port's MAC entries: P2 in the
  segment, P1 on the coordinator's per-port RESET notice (D57, U334;
  section 14).

### 2.8 Security boundary (framing only, no classification)

- **O** pyqemu runs TCG on a stock build, the non-virtualization use
  case; its bugs are not QEMU security bugs
  (`docs/system/security.rst:64-76`;
  `interconnect-protocol.md:507-512`). A build with E3
  (`CONFIG_PYQEMU_LINK`, D56) is not TCG-only; frame the security
  boundary accordingly. Nothing here is classified as a vulnerability.
- **O** The architecture still asks that network traffic be protected
  from other guests "unless explicitly shared with them by the user"
  (`docs/system/security.rst:223-227`). It also asks for least
  privilege (`:229-252`), and says not to run QEMU as root for
  `/dev/net/tun` but to use fd passing or groups instead (`:263-270`).
- **I** Consequences: a segment is explicit composition (only declared
  ports join). Isolation is by V1/V2, not by MAC learning: learning is
  an optimisation, and unknown-unicast flooding leaks. Under the D47
  V0 build, isolation means separate segments (separate medium
  instances). The switch core
  parses guest-controlled Ethernet/802.1Q headers in the coordinator
  process, so it must bound the table, frame size and per-port rate,
  and must never let a frame affect a host resource. Only the uplink
  crosses to the host; every host-exposure item of
  `qemu-esp-wifi-bt.md:64-89` applies to the uplink adapter, not to
  the switch.
- **O** Transport trust is E8's: `none` auth only on private
  transports, TCP needs mutual TLS (`interconnect-protocol.md:483-490`).

### 2.9 Observability

- **I** Per-port counters (rx, tx, flooded, dropped by backpressure,
  dropped as invalid, learnt/aged MACs), a MAC-table dump, and an
  optional pcap writer stamped with **virtual** time. In lockstep that
  gives a capture that is comparable between runs. QEMU's per-NIC
  equivalent is the `filter-dump` object (O `net/dump.c:142`); its
  replay filter is `filter-replay` (O `net/filter-replay.c:23`).

### 2.10 Limits

- **O** STREAM_DATA ≤ 128 KiB (`pyqemu/link/wire.py:30`) is above
  QEMU's own packet buffer `NET_BUFSIZE` = 4096 + 65536
  (`include/net/net.h:20`), so jumbo frames fit the wire.
- **I** Python per-frame cost and relay hops bound throughput. Nothing
  is measured: throughput and latency are `skipped` (no
  implementation). Target is functional networking between MCU-class
  models, not line-rate.

## 3. Comparison: QEMU's per-process netdevs

- **O** `NetClientState` has a single `peer`
  (`include/net/net.h:124`). Outside a hub, a QEMU net client is
  point-to-point.
- **O `hubport`.** "A hub broadcasts incoming packets to all its ports
  except the source port" (`net/hub.c:26`). The receive loop sends to
  every other port (`:49-62`). `can_receive` is true if any other
  port can receive (`:94-112`). Hubs live in one process-wide list
  (`:47`), created on first use by `hubid` (`:182-200`). The option is
  documented as connecting a NIC to "a QEMU emulated hub"
  (`qemu-options.hx:4059-4065`; `qapi/net.json:599-611`; overview in
  `docs/system/devices/net.rst:232-245`). Introspection is via the
  unstable `x-query-network` (`qapi/net.json:1430`).
  - **I** So it is a repeater: no MAC learning, no VLAN, no filtering,
    and in-process only. A guest NIC sees every frame on the hub.
  - **O** If the peer's queue is full and there is no completion
    callback, `qemu_send_packet` drops (`net/queue.c:102-104`,
    `nq_maxlen` 10000 at `:70`). A `link_down` sender drops silently
    (`net/net.c:755-757`).
- **O `socket`.** Exactly one of `listen`, `connect`, `mcast`, `udp` or
  `fd` (`net/socket.c:708-710`).
  - TCP frames carry a `u32` big-endian length (`:83`). `listen`
    accepts one connection and stops listening (`:469-484`).
  - `mcast` is IPv4 multicast with `IP_MULTICAST_LOOP` forced "for
    several QEMUs in same host" (`:277-280`).
  - `udp` is a unicast tunnel (`:644-698`).
  - Documented as the way "to create emulated networks that span
    several QEMU instances" (`docs/system/devices/net.rst:247-252`).
- **O `stream`.** inet, unix or fd (`qemu-options.hx:3084-3088`), with
  the same `u32` big-endian length prefix (`net/stream_data.c:34`).
  The server takes one client at a time: listening stops on accept
  (`:142`) and resumes on disconnect (`:114`). Optional `reconnect-ms`
  (`net/stream.c:220-224`).
- **O `dgram`.** inet multicast (`net/dgram.c:446-449`, loop forced at
  `:210`), unix datagram (`:545`), or fd.
- **I What they give:** unprivileged cross-process links (Unix sockets,
  loopback multicast) on every host QEMU builds them for, macOS
  included. N-way needs either a hub inside one process or a multicast
  group.
- **I What they lack for this agenda:**
  1. No switching: a multicast group or a hub repeats every frame.
  2. Multicast is a host-visible group: any local process that joins
     the group and port sees and injects frames. It has no
     authentication, unlike E8's private transports.
  3. No VLAN.
  4. QEMU-only framing with no virtual timestamp, so it is advisory at
     best and cannot take part in lockstep.
  5. Not peer-neutral: a foreign emulator must speak QEMU's ad hoc
     length-prefix framing and has no handshake.
  6. Per-process scope: hubs cannot span processes (D1 puts one
     machine per process).
- **I** VDE (`-netdev vde`, an external `vde_switch` through
  libvdeplug; O `net/meson.build:43`, `qemu-options.hx:3098` under
  `CONFIG_VDE`) is the closest existing user-space switch. It is a
  host-side external dependency, still QEMU-framed and untimed, and
  optional at build time (`meson_options.txt:259-260`). Adding it would
  be a new dependency, which needs approval.

## 4. Comparison: host bridges

| Backend | What it does | Privilege / host exposure | Platforms (in tree) |
|---|---|---|---|
| `tap` / `bridge` | raw frames on a host L2 interface | Linux opens `/dev/net/tun` + `TUNSETIFF` (O `net/tap-linux.c:39`, `:115`); docs: "configure `sudo`" for the scripts (O `docs/system/devices/net.rst:29-34`); `qemu-bridge-helper` keeps only `CAP_NET_ADMIN` when run setuid (O `qemu-bridge-helper.c:211-229`, `:250-258`); security.rst: never QEMU as root for `/dev/net/tun`, pass fds (O `:263-270`) | Linux; BSD/darwin build `tap-bsd.c` (O `net/meson.build:55-65`, `meson.build:56` lists `darwin` in `bsd_oses`) |
| `user` (slirp) | NAT user stack in the QEMU process | no root (O `docs/system/devices/net.rst:50-53`); guest reaches host sockets/DNS; `hostfwd` opens host listeners (`qemu-esp-wifi-bt.md:74-79`) | any host with libslirp (O `meson.build:1292-1295`, no host-OS gate) |
| `passt` | user-mode stack as a separate daemon over a stream socket or vhost-user | "doesn't require any capability or privilege" (O `docs/system/devices/net.rst:88-91`) | Linux only (O `meson.build:1312-1315`) |
| `vmnet-host`/`-shared`/`-bridged` | Apple vmnet.framework: host-only, NAT, or bridged to a physical NIC | QEMU's status map reads `VMNET_FAILURE` as "possibly not enough privileges" (O `net/vmnet-common.m:36`); root or the vmnet entitlement is required (I, Apple documentation; also `qemu-esp-wifi-bt.md:81`) | macOS (O `meson.build:1240-1249`, `net/meson.build:71-77`) |

- **I** Every host bridge connects the emulated side to the host
  stack. That is where host exposure sits, and it is unchanged by a
  vSwitch. A vSwitch with no uplink exposes nothing to the host
  network. With an uplink, exposure is exactly that of the uplink's
  bridge backend.
- **O** vmnet-host with `net-uuid` gives an isolated network between
  vmnet interfaces only (`qapi/net.json:775-779`). It is a host-OS
  switch, but QEMU-only and privileged (row above).

## 5. macOS implications

- **O** QEMU compiles `tap-bsd.c` on darwin (`net/meson.build:59-60`,
  `meson.build:56`). It opens `/dev/tapN` nodes (`net/tap-bsd.c:53-73`).
  QEMU's TAP docs cover Linux and Windows hosts only
  (`docs/system/devices/net.rst:21-41`).
- **I** macOS ships no `/dev/tapN`. It needs a third-party kernel
  extension, which modern macOS restricts. In practice TAP is not
  available on macOS.
- **O** passt is Linux-only in QEMU (`meson.build:1313`). vmnet is
  macOS's bridge and is privileged (section 4). slirp and the socket
  netdevs (`stream`, `dgram`, unix sockets, loopback multicast) have
  no host-OS gate in `net/meson.build:1-16`.
- **I** A pure user-space vSwitch over loopback, socketpair or a Unix
  socket needs no root, no entitlement, no kext and no host interface.
  It runs the same on Linux and macOS. Only the uplink needs a host
  bridge: slirp (unprivileged NAT) or vmnet (privileged). passt is not
  an option on macOS.
- **O/I** E8 transport caveats on macOS. `socketpair` and loopback are
  private on any host (O `pyqemu/link/transport.py:210`). A
  `UnixListener` is private only where Python has `SO_PEERCRED` (O
  `:325`). **I** CPython on macOS does not expose `SO_PEERCRED`, so
  peers there that connect by Unix path need a token. E8 is tested on
  Linux only (`interconnect-protocol.md:1570-1573`). A macOS run of
  the link tests is `skipped` (no host).

## 6. Relation to D6/E8, D7/E9 and D21

- **I** E8 (D6 R2) is the transport and link layer: framing, sessions,
  typed point-to-point ports and the time mechanism. It is not a
  switch, and it should not grow L2 semantics on the wire. The
  vSwitch is an **L4 composition medium** that terminates `eth` ports
  (`pyqemu-adoption-plan.md:217`, `:363`). P2 places it in the
  coordinator next to the relay; P1 places it as a peer.
- **I** Peer neutrality (D6 R2, `interconnect-protocol.md:44-46`): a
  foreign emulator implementing the wire contract attaches to a
  segment through its `eth` port exactly as a QEMU child does. A
  foreign emulator can also *be* the switch (P1). Nothing requires a
  QEMU netdev on either side.
- **I** D7/E9: a Wi-Fi medium has 802.11 semantics (association,
  airtime, loss) and is a different medium. An emulated AP's wired
  side could be one vSwitch port. Host bridging (D7 U43) is the
  uplink's concern, not the switch's.
- **D47:** the first `eth` model/endpoint is built with the vSwitch
  tests and implementation, not as a separate prerequisite decision.
  None exists today (section 2.1). **D49 chooses E3** (below) for it:
  a fork C `netdev` backend speaking the D6 wire contract with
  `vtime_ns` (new C; the G1-style binding), built by U329 (section
  13), within D21 and D44. **D51-D56 settle E3's surface**
  (section 12): the unstable QAPI arm `x-pyqemu-link`, a build-time
  generated C codec with no C protobuf runtime, `QEMU_CLOCK_VIRTUAL`
  stamps, a chardev transport, an advisory-only lockstep role and the
  default-off `CONFIG_PYQEMU_LINK` build gate.
- **I** D21/G3 candidates for that endpoint:
  - (E1) a stock-child adapter between `-netdev stream,addr.type=fd`
    and an `eth` port: no C change, advisory only (no timestamps);
  - (E2) a Python peripheral NIC with an `eth` `LINK_PORT`: needs
    stream ports for G3 peripherals, a D44 follow-up;
  - (E3) a fork C netdev backend speaking the wire contract with
    `vtime_ns`: new C, the deferred G1-style binding. **Chosen by
    D49**; its QAPI, codec, clock, transport, lockstep and security
    choices are D51-D56 (section 12).

## 7. What the vSwitch adds over QEMU + host bridges (summary)

| Need | QEMU hub/socket/stream/dgram | host bridge | vSwitch (P2) |
|---|---|---|---|
| N-way across processes without host exposure | only multicast, host-visible | via a host L2 segment (privileged) | yes, private transports |
| MAC learning | no | host bridge does | yes |
| VLAN isolation | no | host VLAN config (privileged) | separate segments under V0 (D47); V1/V2 on demand |
| non-QEMU peers | QEMU framing, no handshake | via the host network | D6 wire contract |
| lockstep / virtual-time stamps | no | no (host time) | yes (2.5) |
| macOS, unprivileged | yes (sockets) | slirp only; vmnet privileged | yes |
| reaches the host network | no | yes | only through an uplink |

## 8. Pitfalls

- Do not add L2 semantics to the wire contract. `eth` stays a
  point-to-point frame stream, and switching is a composition concern.
- D47 builds P1, but do not use it in clock-synchronized mode until
  the second relay leg is solved (section 9, open). Late frames can
  fail the run (`synchronization-design.md:1102`). P2 is the lockstep
  placement.
- MAC learning is not isolation. Use segments/VLANs for that.
- No STP: forbid loops by construction (one uplink per segment; the
  composition is a tree).
- An uplink makes runs non-repeatable. Report it in the run status.

## 9. Decision (D47, signed 2026-12-22, user)

Store: `qemu:D47`; record: `.agents/decisions.md` D47 (with the
2026-12-22 clarification of the ordering stamp and the receiver
timeline, section 10). The note had
recommended B; the user chose **A**. The option table is kept as
context:

| Option | What | For | Against |
|---|---|---|---|
| **A. Build now in E8 (chosen, D47)** | P3 core + P2 coordinator medium (learning, flooding, V1 segments, counters, pcap); tested with stub peers over `eth` like `test_can_eth` | settles the medium API early; proves lockstep ordering for multipoint traffic; macOS-neutral | no QEMU NIC can use it yet (2.1); risk of designing the API without a real consumer |
| **B. Build later, staged (the note's recommendation, not chosen)** | record the architecture now (this note). Build when the first `eth` endpoint lands (E1/E2/E3) or a composition needs >2 Ethernet nodes, a non-QEMU peer, or lockstep networking. Stage 1: P3 core + P2 medium, V0/V1, no uplink. Stage 2: V2 and an uplink adapter (passt on Linux, slirp-child or vmnet on macOS) on demand | no speculative code; the first consumer shapes the API; meanwhile QEMU-only multi-instance networking already works unprivileged via `stream`/`dgram` (section 3) | until then no switching, no lockstep networking, no foreign Ethernet peers |
| **C. Do not build** | use `hubport` within a process, `stream`/`dgram`/`socket` across processes, and host bridges for host access | zero new code | QEMU-only and untimed, multicast host exposure, no VLAN or learning, not peer-neutral (contradicts the D6 R2 direction for foreign peers) |

**Resolution (D47):**

| Item | Resolved |
|---|---|
| Build | **A**: build now in E8 |
| Placement | **P2** coordinator medium (the lockstep placement) **and P1** switch peer (so a foreign switch gets the same treatment as ours), on the **P3** core (section 2.2) |
| VLAN | **V0** for the first build: 802.1Q tags pass through, one learning table (section 2.4) |
| Ordering | **D-strict** in clock-synchronized mode (buffer a quantum's frames, forward at the barrier ordered by `(vtime_ns, ingress port id)`); forward on receipt in performance mode (section 2.5) |
| MAC aging clock | virtual time in clock-synchronized mode, host time in performance mode (section 2.3) |
| Uplink | Linux first, QEMU's own `tap`/`bridge`; slirp only when explicitly requested; vmnet on macOS; off by default; at most one per segment; no STP (section 2.6) |
| First `eth` endpoint | built with the vSwitch tests and implementation; no separate prerequisite decision (section 6) |
| Dependencies / wire | no new external dependency; no D6 wire change |

**Still open (not approved by D47; items 1, 5 and 6 resolved below):**

2. **P1 in clock-synchronized mode:** the second relay leg sits
   outside the barrier (section 2.5). Whether P1 is refused in
   lockstep, limited to advisory mode, or given a barrier protocol is
   not decided. (U327 builds P1 as an advisory peer without a barrier
   protocol and claims no lockstep ordering; that does not settle this
   item: the coordinator neither refuses nor warns about P1 in
   lockstep.)
3. **V1/V2:** on demand, each with its own approval.
4. **Uplink adapter shape:** a QEMU tap/bridge child joined by
   `hubport`/`stream`, or a coordinator adapter holding a passed TAP
   fd (section 2.6). Also the macOS vmnet entitlement/root handling.
   **Resolved by D93** (signed 2026-12-31, user): the guest-less QEMU
   child, built by U328 (section 15); the vmnet handling is the
   child's (root or entitlement), untested here.

**D47 items 1, 5 and 6, resolved later:**

- **Item 1 (P1 originator-timestamp forwarding):** resolved by **D48**:
  an optional `vtime_ns` parameter on `PeerLink.stream_send`
  (`pyqemu/link/peer.py:653-668`; default `None` = sender's own clock).
  U327 adds it with tests (section 11).
- **Item 5 (public spelling):** resolved by **D50** and exported by
  **U330**: `Coordinator.add_segment`/`segment` and `EthSegment`
  (`attach`/`status`/`mac_table` and options) are exported from
  `pyqemu.link`; `pyqemu.link.switch` `ForwardingCore`/`Verdict`/
  `PORT_COUNTERS` are public in that module. A public spelling goes to
  the user before export, as for U39/U40
  (`interconnect-protocol.md:1551-1563`).
- **Item 6 (first endpoint choice):** resolved by **D49**: E3, a fork
  C `netdev` backend speaking the D6 wire contract with `vtime_ns`.
  **D51-D56** settle its QAPI surface, codec, clock, transport,
  lockstep role and build gate (section 12). U329 builds it
  (section 13).

The E3 design choices that were still open after D49 are settled by
D51-D56 (section 12); they are not open items. Item 2 (P1 in
clock-synchronized mode) and V1/V2 remain open above; item 4 (the
uplink adapter shape) is resolved by D93 and built by U328.

The work order is the D47 "On sign-off" entry in
`.agents/decisions.md`, plus D48 (U327), D49 (U329) and D50 (U330)
below it, and E3's D51-D56 (U329). Store nodes for the build are the
main session's to open.

## 10. U326 implementation record (D47 stage 1)

U326 (2026-12-22, landed `c8dd84f1c8`) builds the P3 core and
the P2 coordinator medium. No wire or schema change (`link.proto`
untouched), no `PeerLink` change, no new dependency, no C change.
U326 itself re-exported nothing from `pyqemu.link`; U330 (D50) exports
`EthSegment` from `pyqemu.link` and makes `ForwardingCore`, `Verdict`
and `PORT_COUNTERS` public in `pyqemu.link.switch`.

**P3 core** (`pyqemu/link/switch.py`, `ForwardingCore`): pure Python,
no transport, clock, thread or module-level mutable state; the owner
passes the time of each call and serialises the calls.

- `process(port, frame, now) -> Verdict(kind, egress)`; `kind` is
  `unicast`, `flood`, `filtered` (destination learnt on the ingress
  port), `invalid`, `down` or `rate`. Learning `src -> port` happens
  before the destination lookup; a source seen on another port moves
  (`moved`).
- Invalid (dropped, `dropped_invalid`, never learnt): shorter than 14
  bytes, longer than `max_frame` (default 69632 = QEMU's
  `NET_BUFSIZE`), or a multicast/broadcast source. An all-zero source
  is learnt (not treated as invalid). A frame of a port that is down by
  the time it is processed (a D-strict frame whose sender went DOWN
  before the barrier) is `dropped_down`.
- V0: only the two MACs at fixed offsets and the length are read; an
  802.1Q frame passes through byte for byte and all VLANs share one
  table.
- Bounds: `max_entries` (default 4096; a new MAC past it is not learnt,
  `learn_full`, and its traffic floods; existing entries stay),
  `rate_frames` per `rate_window_ns` per port on the caller's clock
  (default 100000 per 1 s; `dropped_rate`).
- Aging: `aging_ns` (default 300 s, the 802.1D default) on the caller's
  clock. Every `process` call (valid frame or not) and `age(now)` sweep
  the table first. The core's time is monotone (an earlier time is
  taken as the latest seen), so the owner must bound the times it
  passes: one far-future time would stop aging and pin every rate
  window. The segment clamps its lockstep stamps (below).
- `set_port(port, up, sink)` and `flush_port(port)`; a port that is
  down or not a sink (an output-only `eth` port) is never an egress.
- Per-port counters (`switch.PORT_COUNTERS`): `rx`, `rx_bytes`, `tx`,
  `tx_bytes`, `unicast`, `flooded`, `filtered`, `dropped_invalid`,
  `dropped_down`, `dropped_rate`, `dropped_buffer`, `dropped` (unicast
  copies not delivered), `dropped_flood` (flood copies not delivered),
  `learnt`, `moved`, `aged`, `flushed`; core-level `learn_full`.

**P2 medium** (`pyqemu/link/coordinator.py`, `EthSegment`;
`Coordinator.add_segment(name, **options)`, `Coordinator.segment(name)`,
`EthSegment.attach(peer_id, port) -> index`, `.status()`,
`.mac_table()`):

- Attachment reuses the point-to-point `eth` stream port: a segment
  port is bound at PORTS like a linked port (any direction of an `eth`
  port; a non-`eth` port is not bound) and its STREAM_DATA is routed
  to the segment instead of one partner (`_route`). A port joins one
  link or one segment; attach before the peer attaches, as `connect`.
- No policy or performance mode: forwarded on receipt on the source
  session's reader thread; aging and rate on host `time.monotonic_ns`
  (`host_clock=` injects another clock). A copy keeps the originator's
  `vtime_ns`.
- `clock_synchronized` (D-strict): frames are buffered and processed at
  the barrier. `_TimeMaster.waiting` calls `Coordinator._barrier` when
  every participant stands WAITING, and `run_until` calls it before the
  grants it makes, so the copies are queued before any GRANT of the
  next round (per-target FIFO). Learning and aging happen there, in
  `(stamp, segment attach index, arrival)` order, so flood versus
  unicast does not depend on reader-thread scheduling.
- **Ordering stamp (D47 clarification, user-confirmed 2026-12-22):**
  the stamp on the master timeline, `vtime_ns - base` of a claimed
  participant (raw stamps of peers with different bases are not
  comparable); a frame of a peer that is not a participant gets the
  master time of the last barrier ("stamped on arrival at the
  composition time", as section 2.5 says for uplink ingress). The
  tie-break is the segment attach index, not the wire port id. Aging
  uses the same timeline.
- **Clamp (implementer choice, U326):** a participant's stamp is clamped to the granted quantum
  `[last barrier, master time]` (`_TimeMaster.stamp`), so a broken or
  hostile `vtime_ns` cannot reorder a frame past a barrier, stop aging
  or pin the rate windows.
- **Receiver timeline (D47 clarification, user-confirmed):** a copy
  for a claimed participant is rebased to `its base + stamp`, so a
  frame stamped in quantum k is at most one quantum late at any
  participant, whatever the bases. *Implementer choice (U326, not
  user-confirmed):* a copy for a peer that is not a participant (no
  base, no timeline) carries the master-timeline stamp itself.
- **Buffer bounds and fairness (implementer choice, U326):**
  `max_buffer_frames` (65536) and
  `max_buffer_bytes` (16 MiB) in total, and per port its fair share
  (the totals divided by the number of segment ports; the byte share
  is at least one `max_frame`). Past either, the frame is
  `dropped_buffer` (segment and port counter) plus the source's
  `stats['dropped']`; a flooding port loses only its own excess.
- `run_until` returns only once the last barrier's flush has sent its
  copies (`_TimeMaster.flushing`, decremented after `_barrier` without
  `_TimeMaster._lock` held), so `status()`/`mac_table()` right after it
  show the quantum.
- At a failed or closed run (`_TimeMaster.fail`/`close`, also through
  `Coordinator.close`) the held frames are dropped and counted
  (`discarded`) and the buffer is emptied, which releases the source
  sessions it referenced; a frame that reaches the segment after that
  (a non-participant still attached, or one a reader hands over during
  `Coordinator.close`) is dropped and counted the same way, never held. A lockstep coordinator that never reaches a
  barrier keeps frames held up to the bounds until it fails or closes.
- Backpressure per E8 section 10: each copy is checked against its
  target's `max_queue_bytes`; over it, or a target not up, the copy is
  dropped and counted (target `stats['backpressure']`, segment port
  `dropped` or `dropped_flood`; a lost unicast also counts in the
  source's `stats['dropped']`). No ERROR; the source stays up.
- MAC flush: session DOWN, a new session binding the port (reconnect)
  and a RESET notice; the up/down events run under `coord._lock` so a
  new session's `up` cannot be overtaken by the old one's `down`.
- Locks: `EthSegment._lock` nests inside `coord._lock` and is never
  held across a send; `_flush_lock` keeps two barriers' deliveries
  apart. No new mutable global.

**Tests** (`tests/pyqemu/test_vswitch.py`, meson `pyqemu-vswitch`, 31
cases: 4 core cases and 2 export/wording cases that always run, 7
segment cases without a policy, the same 7 plus a mode check in
performance mode, and 10 lockstep cases with stub virtual-clock peers;
the link cases skip like `pyqemu-link`):

| Case | Observed |
|---|---|
| core learning/flooding/invalid/down/bounds/aging | as specified above |
| learning, unicast vs flood | unknown unicast to both others, the reply to one port, counters (`rx`, `tx`, `tx_bytes`, `unicast`, `flooded`, `learnt`) exact |
| V0 | VID 10, VID 20 and a priority tag pass byte for byte; one entry for a MAC seen on two VLANs |
| invalid | multicast source and runt counted, source up |
| host aging | injected host clock: unicast before 1 ms, flood after; `aged` 1 |
| DOWN / reconnect / RESET | entries flushed each time; a down port gets no flood; reconnect brings the port up with an empty entry set |
| backpressure | target queue over the limit: 2 flood copies and 1 unicast dropped and counted, the other port still served, no session DOWN |
| D-strict order | bases 2000/50000, receiver 1000; a frame at offset 7500 arriving 0.2 s before one at offset 2500 is delivered second; a tie at offset 5000 goes to attach index 0 though it arrived second; copies rebased to 1000 + stamp |
| one-quantum bound | 6 + 1 quanta of 10 µs, frames every quantum: each delivered while the receiver had k grants (before GRANT k+1); max lateness Q/2 and Q-1 ns (<= Q); no run failure |
| higher-base receiver | sender base 2000, receiver 90000: copies at 90100 and 90000 + Q + 9000, max lateness Q-100, no run failure (without the rebase the run fails) |
| stamp clamp | a stamp of 2^62: clamped to the master time Q; 2 frames/Q rate never trips for a 1-frame/Q port; the far-future MAC still ages |
| fair share | 6 frames, 3 ports: a sends 5, b 1; b's and 2 of a's delivered, a's 3 `dropped_buffer` (a's `stats['dropped']` 3), b none |
| held + non-participant | a frame of a non-participant sent while the run is held is buffered and sent before the next GRANT; in quantum 2 its stamp (Q) orders it before a participant's Q + 100 that arrived first; the non-participant receives a's copy at the stamp Q + 100 |
| final-barrier status | with a flush slowed by 0.2 s, `status()` right after `run_until` shows `buffered` 0 and the copy sent |
| discard on close / fail | a held frame: `Coordinator.close` or a participant DOWN (run failed) leaves `buffered` 0, `discarded` 1, the buffer empty; nothing delivered; a frame reaching the segment afterwards (handed to `_ingress` after the close; sent by the still-attached non-participant after the failure) is not held: `discarded` 2, `buffered` 0 |
| virtual aging | aging 2 quanta: unicast in quantum 2, flood in quantum 6 (`aged` 1); the injected host clock is never read |
| public exports (D50, U330) | `EthSegment` in `pyqemu.link.__all__` and importable; `Coordinator.add_segment`/`segment`, `EthSegment.attach`/`status`/`mac_table` and `switch.ForwardingCore`/`Verdict`/`PORT_COUNTERS` reachable; provisional `faults`/`bridge` names not exported; the edited docstrings say no provisional wording |

Fail-before (each change undone in turn in the source, then restored;
the restored file was compared against a saved copy): forwarding on
receipt under lockstep fails `test_strict_order` and
`test_virtual_aging`; sorting by arrival fails `test_strict_order`;
no rebase fails `test_strict_order`, `test_higher_base_receiver`,
`test_held_non_participant`, `test_stamp_clamp`; no clamp fails
`test_stamp_clamp`; no fair share fails `test_fair_share`; no flush
wait in `run_until` fails `test_final_barrier_status`; no discard fails
both discard tests; holding frames that arrive after the run ended
fails both discard tests.

Commands (in the task worktree's `build-u326`, configured
`--target-list=arm-softmmu --disable-docs`, `ninja pyvenv/pyqemu.group
pyqemu-link-schema`): `./run meson test --no-rebuild --suite pyqemu
pyqemu-vswitch pyqemu-link pyqemu-link-net pyqemu-link-bridge
pyqemu-link-fault`; `test_lockstep.py --gendir .` and
`test_performance.py --gendir .` stub cases (the spawned-machine cases
skip: no `python_bindings` extension in this tree). Results and the
stability count are in the delivery report.

**Not done / follow-ups:** the pcap writer with virtual timestamps
(deferred: it needs an output-file option on the segment API and a
capture format decision); a mirror/monitor port (an input-only port
gets floods only, not every frame); P1 and `stream_send` `vtime_ns`
(D48, U327, section 11; P1's lockstep open item remains, section 9);
V1/V2; the uplink; throughput and latency (`skipped`, not measured);
the first `eth` endpoint (E3, D49, D51-D56; U329, section 13). The public
spelling (`add_segment`, `segment`, `EthSegment`, its options and
`status()` keys, the `switch` module names) is exported per D50 by
U330 (`EthSegment` from `pyqemu.link`; `ForwardingCore`/`Verdict`/
`PORT_COUNTERS` public in `pyqemu.link.switch`); `SwitchPeer` (P1) is
exported from `pyqemu.link` by U333 (D58, section 11).

## 11. U327 implementation record (P1 and D48)

U327 (2026-12-22, branch `qemu/u327`, landed `1c13c3bdf7`) adds the
D48 parameter and the P1 switch peer. No wire or schema change
(`link.proto` untouched), no coordinator change, no new dependency, no
C change, no module-level mutable state; `pyqemu/link/__init__.py`
was untouched by U327 (U333 later exports `SwitchPeer`, below).

**D48** (`pyqemu/link/peer.py`, `PeerLink.stream_send(port, data,
vtime_ns=None)`): None stamps each event with the sender's clock, as
before; an explicit stamp is validated as `set_level`'s (a bool, a
non-int, a negative or a value >= 2^64 is `ValueError`, before
anything is sent) and stamps every event. A UART stream split into
several events carries the same explicit stamp on each chunk (the
bytes were made at one time). The CAN/ETH one-frame-per-event cap and
the empty check are unchanged.

**P1** (`pyqemu/link/switch.py`, `SwitchPeer`; **public API** per D58,
exported from `pyqemu.link` by U333 below; the spelling is the U327
proposal and D50's export list is extended by D58):
`SwitchPeer(transport, peer_id, ports, *, <ForwardingCore options>,
host_clock=None, on_down=None, **link_options)` with `.start()`,
`.close()`, `.bye()`, `.is_down`, `.link` (the `PeerLink`),
`.flush_port(name)`, `.status()` and `.mac_table()`.

- An ordinary `PeerLink` with N `eth` ports (names = `inout`, or
  `(name, direction)`; an `in` port is never a flood egress, and a
  known unicast to it is a plain `dropped`, below); each is linked
  point-to-point by `Coordinator.connect`. A port is up once the
  coordinator bound it at WELCOME (brought up before the first frame is
  served).
- Forwarding on receipt on the link's reader thread through the P3
  core (same learning, unicast/flood/filter, V0, invalid, table and
  rate rules as P2). Each copy is sent with
  `stream_send(port, frame, vtime_ns=<originator's stamp>)`; the
  switch's own clock is never on a forwarded frame.
- **Advisory only.** No vclock (refused with `TypeError`, as
  `before_waiting`), no `time.lockstep` offered (a `caps` option that
  contains it is refused with `ValueError`), no barrier protocol;
  `status()['lockstep']` is always False; `status()['up']` is True
  only while the session is WELCOMEd and not DOWN. Lockstep ordering is not
  claimed: the second relay leg is outside the barrier (section 2.5).
  Use P2 (`EthSegment`) for clock-synchronized runs. D47 open item 2
  stays open.
- **Clock (implementer choice, U327):** aging and the rate bound run on
  host `time.monotonic_ns` (`host_clock=` injects another), as D47 asks
  for performance mode and as P2 without a policy. Frame stamps are not
  used as the aging clock (bases differ; one far-future stamp would
  stop aging). The `clock=` link option stamps only the switch's own
  frames (PING, CLOCK, BYE); caveat (documented, not refused): the
  session's advisory lateness counters compare each originator's stamp
  with that clock, meaningful only on one shared timeline; with the
  default clock (0) nothing counts late.
- An `in` port is never a flood egress (the core floods to sinks
  only), but the core's known unicast does not check `sink`: a frame
  to a MAC learnt on an `in` port is a plain `dropped` on that port,
  with no send, warning or error, as P2 counts a target that is no
  sink (`coordinator.py` `_deliver`). An `out` port is an egress only.
- Faults: a copy whose send raises `LinkDown` (or another `LinkError`/
  `ValueError`, also logged and counted in `counters['errors']`) is
  dropped and counted per port (`dropped`, `dropped_flood`); any other
  exception is caught in the handler, logged and counted in
  `counters['errors']`, so nothing reaches `PeerLink`'s handler
  boundary; the per-port counts of the copies already decided for that
  frame are still applied. Relay drops at the coordinator (a partner
  DOWN or over its queue) are the coordinator's counters, not the
  switch's.
- Teardown: the switch's session DOWN (close, BYE, a failure) takes
  every port down and flushes the table, then calls `on_down`. A new
  session is a new `SwitchPeer`. As built by U327 the switch could not
  see a link partner go DOWN, reconnect or reset; U334 (D57) adds the
  coordinator's per-port RESET notice for that (section 14).
- Locking: `SwitchPeer._lock` serialises the core between the reader
  thread, the DOWN hook and `status`/`mac_table`/`flush_port`; it is
  never held across a send.

**Tests:** `tests/pyqemu/test_link.py` `test_stream_vtime` (meson
`pyqemu-link`, also run by `pyqemu-link-net` over Unix and TLS):
default stamp, explicit 0, 99, 2^64-1 on eth/can, a split UART stream
with one stamp per chunk, invalid values (bool, negative, 2^64, float,
str, bytes) on every stream kind, cap and empty checks with a stamp.
`tests/pyqemu/test_vswitch_peer.py` (meson `pyqemu-vswitch-peer`, 14
cases, a switch peer with three ports and stub peers): learning,
unicast/flood, exact counters and MAC table, originator stamps on
every copy (never the switch clock), explicit originator stamps,
V0 pass-through, invalid frames, host aging, rate bound (and two
switches without shared state), a lost copy counted and an unexpected
error contained, an error on a later copy (the earlier copy's `tx`
kept), `flush_port` after a partner DOWN, teardown by `close` and by
`bye` (ports down, table flushed, `on_down`, stations stay up), status
of an unstarted switch, constructor errors (vclock, before_waiting,
non-callable host_clock/on_down, `time.lockstep` in caps), and
`in`/`out` ports (an out-only egress; 3 frames to a MAC learnt on an
in-only port: `dropped` 3, no warning, `errors` 0).
Fail-before: forwarding without `vtime_ns` fails
`test_learning_unicast_flood`, `test_originator_stamp` and
`test_failed_copy_and_error`; the first review round's code fails
`test_directions` (the in-only drop), `test_later_copy_raises`,
`test_unstarted_status` and `test_constructor` (caps).

Commands (in `build-u327`, configured `--target-list=arm-softmmu
--disable-docs`, `ninja pyvenv/pyqemu.group pyqemu-link-schema`):
`./run meson test --no-rebuild --suite pyqemu pyqemu-vswitch
pyqemu-vswitch-peer pyqemu-link pyqemu-link-net pyqemu-link-bridge
pyqemu-link-fault`. Results are in the delivery report.

**Not done / follow-ups:** P1 in clock-synchronized mode (D47 open
item 2: refuse, advisory-only, or a barrier protocol); a partner
DOWN/RESET signal for P1 is implemented by U334 under D57 (section
14).

**U333 (D58, 2026-12-23, user): export `SwitchPeer`.** U333 exports
`SwitchPeer` from `pyqemu.link`: `pyqemu/link/__init__.py` imports it
from `.switch`, adds it to `__all__` and documents P1 in the module
docstring; the `pyqemu.link.switch` docstring states it is public API
per D58/U333 (no logic change in `switch.py`). `ForwardingCore`,
`Verdict` and `PORT_COUNTERS` stay public in `pyqemu.link.switch` and
are not re-exported; the provisional `bridge` and `faults` names stay
out of `__all__`. `SwitchPeer` remains advisory-only (no
`time.lockstep`, no vclock); D47 open item 2 remains open. Tests:
`tests/pyqemu/test_vswitch.py` `ExportTest` checks `SwitchPeer` in
`__all__`, importable from `pyqemu.link` and still
`pyqemu.link.switch.SwitchPeer`; the wording check fails on "not
exported". No wire, schema, dependency or C change.

## 12. E3 endpoint decisions (D51-D56, signed 2026-12-23, user)

Store: `qemu:D51`-`qemu:D56`; the signed entries are in
`.agents/decisions.md` D51-D56. These settle the E3 choices that were
open after D49. U329 implements them (section 13).

- **D51 — QAPI netdev surface:** public QAPI `Netdev` union arm
  `x-pyqemu-link` (unstable feature; `--enable-pyqemu-link` /
  `CONFIG_PYQEMU_LINK` default off), options `id`, `chardev`,
  `peer-id`, `port` (default `eth`), `auth=none|tls|token`,
  `token-secret`, `heartbeat-ms`. Works in stock and pyqemu children;
  the fork's first QAPI change.
- **D52 — D6 wire codec:** build-time generator from `link.proto`
  (protoc descriptor set or an in-tree generator) produces the C
  codec; no protobuf runtime in the C build; build-time tooling only
  when `CONFIG_PYQEMU_LINK` is enabled. Amends D33's Python-only
  scope to permit build-time generation, not a C runtime.
- **D53 — `vtime_ns` source:** `QEMU_CLOCK_VIRTUAL` always. E3 stamps
  it on TX under the BQL and applies frames on RX at
  `qemu_send_packet`, with advisory CLOCK heartbeats and lateness
  counters. No lockstep claim; D47 non-participant rules still apply.
- **D54 — transport:** a `chardev=` id, reusing existing fd/unix/tcp
  chardevs plus `tls-creds`/`tls-authz`; no new transport or TLS code
  in the netdev.
- **D55 — lockstep role:** advisory-only. Own peer id, no
  `time.lockstep` offered; the coordinator admits it but never claims
  it; in clock-synchronized mode its frames use the master timeline
  and its `vtime_ns` does not affect ordering. P2 `EthSegment`
  remains the lockstep placement; D47 open item 2 stays open.
- **D56 — security gate:** default-off fork build gate
  `--enable-pyqemu-link` / `CONFIG_PYQEMU_LINK`; only compiled into
  `qemu-system` when explicitly enabled. A build with E3 is not
  TCG-only; frame the security boundary accordingly. No vulnerability
  is classified here.

**U329 analysis notes (recorded with D55):**

- D47's non-participant stamp rule makes E3's `vtime_ns` ineffective
  in lockstep; D55 resolves that by keeping E3 advisory-only rather
  than giving it a lockstep role.
- E3 duplicates the D6 session machinery in C.
- The `SwitchPeer` spelling is approved and exported by U333 (D58,
  section 11); D47 open item 2 remains open.
- U326 (stage 1, `c8dd84f1c8`), U327 (P1 and D48, `1c13c3bdf7`),
  U330 (D50 export, `18912e00a8`) and U329 (E3, `6dff42eda5`) are
  landed.

## 13. U329 implementation record (E3, D49 and D51-D56)

U329 (2026-12-23, landed, `6dff42eda5`, on top of `76d718f317`).
D51-D56 are implemented; D47 open item 2 (P1 in clock-synchronized
mode) stays open; `SwitchPeer` is exported by U333 (D58, section 11).
No change to `link.proto` or `pyqemu/link/*.py`.

- **Build gate (D56):** meson option `pyqemu_link` (boolean, default
  false; configure `--enable-pyqemu-link`), `CONFIG_PYQEMU_LINK` in
  `config-host.h`. Off: no backend, no generator run, the QAPI arm is
  compiled out (`-netdev x-pyqemu-link` is an unknown type).
- **QAPI (D51):** `NetClientDriver` member `x-pyqemu-link` (`'if':
  'CONFIG_PYQEMU_LINK'`, feature `unstable`), `Netdev` arm
  `NetdevXPyqemuLinkOptions` {`chardev`, `peer-id`, `auth`
  (`NetdevXPyqemuLinkAuth`: none/tls/token), optional `port` (default
  `eth`), `token-secret`, `heartbeat-ms` (uint32, default 1000, 0 =
  off)}. QAPI does not accept the `unstable` feature on types, so it
  is on the enum member only. A conditional enum member with features
  exposed a QAPI generator bug (the `.features` table entry was not
  under the member's `#if`): fixed in `scripts/qapi/types.py`.
  Checks: `peer-id`/`port` 1-1024 bytes of UTF-8; `token-secret`
  required with and only with `auth=token`, resolved with
  `qcrypto_secret_lookup` (1-4096 bytes, zeroed on free).
- **Codec (D52):** `scripts/pyqemu-link-codegen.py` parses the proto3
  subset of `link.proto` (refusing anything outside it) and writes
  `<build>/net/pyqemu-link-proto.{h,c}`; wire primitives in
  `net/pyqemu-link-pb.{c,h}`. Deterministic, never checked in; no
  protoc and no protobuf runtime in C. Decoding rules: see
  `interconnect-protocol.md` U329 record (groups refused, the one
  deliberate difference from protobuf).
- **Netdev (`net/pyqemu-link.c`, D53-D55):** a chardev frontend (D54),
  everything under the BQL on main-loop callbacks; per-instance state
  only (no globals). `PEER_QEMU`, one inout `PORT_ETH`, caps
  `port.stream` only. TX: guest frame -> STREAM_DATA stamped
  `QEMU_CLOCK_VIRTUAL`, dropped and counted when the session is not up,
  the port unbound, the frame empty or over `NET_BUFSIZE` (69632), or
  the send buffer over 1 MiB. RX: STREAM_DATA applied at once with
  `qemu_send_packet_async`, lateness timed there; dropped and counted
  over `NET_BUFSIZE` or with 64 frames still queued in the net layer.
  The link of the client follows the session (down until WELCOME).
  Counters and state are in `info network`. A session this side ends
  asks the chardev to disconnect from a bottom half: a socket chardev
  closes (with `reconnect-ms`, a new session follows); an fd or pipe
  chardev has no disconnect and stays open, its input discarded.
  Netdev deletion sends BYE (best effort, non-blocking). A dropped RX
  frame is never applied, so it counts in `events_dropped` only, not
  in the lateness counters.
- **Placement:** in clock-synchronized mode E3 is admitted, never
  claimed, so its frames follow D47's non-participant rule; P2
  `EthSegment` remains the lockstep placement.
- **Security (D56):** a build with E3 is not TCG-only (the backend can
  serve a KVM machine), so the security boundary of
  `docs/system/security.rst` can apply to it; the gate is off by
  default, every frame is bounded and decoded defensively, a malformed
  frame closes the transport, `auth=none` is for private transports
  (the coordinator enforces it) and TLS/authz are the chardev's. No
  vulnerability is classified here.
- **Tests:** `test-pyqemu-link-codec` (unit: golden frames produced
  by the Python protobuf runtime, malformed and merge vectors);
  `pyqemu-link-netdev-arm` (`tests/pyqemu/test_link_netdev.py`: a stock
  `qemu-system-arm -M none`, hub-bridged to a `stream` netdev served
  by the test; real coordinator plus stub peer, EthSegment, lockstep
  admission, token auth/refusal, a raw protobuf peer for the wire
  rules, TX/RX backpressure, heartbeat, handshake timeout, teardown).
  Not covered: TLS chardev (`auth=tls`), a guest NIC, pyqemu children
  (the backend is in `system_ss`, so a pyqemu build with the gate on
  would carry it; not built or tested here). U494 (section 16) covers
  the pyqemu child and the first guest NIC.
- **Debt:** E3 duplicates the PeerLink session rules in C (kept in
  step by the conformance test, not by shared code); no trace events
  (`net/trace-events` was outside the file set); a backend whose NIC
  peer outlives `netdev_del` keeps its session until the NIC goes
  (QEMU's usual backend lifetime) and keeps driving that NIC's link
  state from later sessions, as passt and vhost-user do (untested);
  the QAPI generator fix (`scripts/qapi/types.py`, conditional enum
  members with features) is a separate commit before U329 and an
  upstream candidate.

## 14. U334 implementation record (D57 A1: P1 partner notices)

U334 (2026-12-23, branch `qemu/u334` from `6dff42eda5`, staged, not
yet integrated). D57 (signed, option A1) is recorded in
`.agents/decisions.md` by U338, not here. No change to `link.proto`,
`wire.py` or `pyqemu/link/__init__.py`; the wire side is in
`interconnect-protocol.md` (U334 record).

- The coordinator sends MSG_RESET to a point-to-point link partner's
  bound port when a peer's session goes DOWN, when a new session of it
  binds a port an earlier session bound (reconnect; a first attach
  sends none) and when it sends a RESET notice; a closing coordinator
  sends none. Segment ports (P2) keep their own flush and get no
  notice; unrelated ports get none.
- `PeerLink` passes a notice for a bound port to the new optional
  `Port.reset(reason)` field (default None).
- `SwitchPeer` gives each switch port `reset=partial(_partner_reset,
  index)`: under `_lock` it flushes only that port's entries
  (`flushed` counter), leaves the port up and records `resets` and
  `reset_reason` per port in `status()['ports']`. Until the partner
  speaks again its MACs flood. A reconnect is two notices (DOWN, then
  the new session's bind); the DOWN notice may trail the new session's
  first frames (then one entry is relearnt after a flood).
  `flush_port` stays for an owner that knows more.
- Still advisory only: no `time.lockstep`, no vclock; D47 open item 2
  stays open. `SwitchPeer` export is U333's (not assumed here; the tests
  import it from `pyqemu.link.switch`). No new module globals: the
  per-port lists are per instance and the coordinator's `_was_bound`
  set is per instance and bounded by its links.
- Tests (`tests/pyqemu/test_vswitch_peer.py`, meson
  `pyqemu-vswitch-peer`, now 18 cases): no notice at the stations'
  first attach (`resets` 0, no `reset_sent`); `test_partner_down`
  (a's DOWN: p0 flushed and up, mac(2)/mac(3) kept, b -> mac(1)
  unicast before and flood after, `reset_sent` 1, `flush_port` still
  works); `test_recipient_port_id` (b's eth0 is id 1, its partner p1
  is id 2 at the switch: the notice carries 2 and flushes p1, c's DOWN
  carries 3 and flushes p2, p0 untouched); `test_partner_reconnect`
  (with the DOWN notice suppressed the reconnect notice alone flushes
  the old entry; its reason names the
  new session id; unicast resumes after relearning; a second reconnect
  gives DOWN plus reconnect, other ports 0); `test_partner_reset_notice`
  (exact reason, flood until a speaks, then unicast);
  `MixedNoticeTest.test_scope` (a's eth0 on p0 and eth1 on a segment
  with z: only p0 notified, the segment flushed itself, b and z get no
  notice, `reset_sent` 2). The old `test_flush_port` (which relied on
  the switch not seeing a partner DOWN) became `test_partner_down`.
  Fail-before: with the U334 coordinator reverted, `test_partner_down`,
  `test_partner_reconnect`, `test_partner_reset_notice` and
  `test_scope` fail; with the sender's port id put in `Envelope.port`
  only `test_recipient_port_id` fails (the other links have equal ids);
  without the close guard `test_link.py`
  `PartnerNoticeTest.test_close_sends_none` fails; with all three
  source files reverted every new case fails (no `Port.reset`).

## 15. U328 implementation record (the P2 host uplink, D47)

U328 (2026-12-31, branch `qemu/u328` from `1c0f0bf0ce`, staged, not
integrated). No wire or schema change, no `PeerLink` change, no C
change, no new dependency, no module-level mutable state.

**Adapter shape (D47 open item 4, resolved by D93):** the QEMU child
of section 2.6, not a passed TAP fd held by Python. It is the only
option that serves tap/bridge on Linux and vmnet on macOS with one
code path, keeps all host-network code in QEMU, and needs no new
Python dependency (Python cannot open vmnet). `pyqemu/link/uplink.py`
`EthUplink` starts:

    <binary> -M none -nodefaults -display none
      -run-with exit-with-parent=on
      -chardev socket,id=qmp,fd=<Q> -object monitor-qmp,id=qmp,chardev=qmp
      -netdev <backend>,id=uplink
      -netdev stream,id=switch,server=off,addr.type=fd,addr.str=<D>
      -netdev hubport,id=h0,hubid=0,netdev=uplink
      -netdev hubport,id=h1,hubid=0,netdev=switch  [extra_args]

`<D>`/`<Q>` are inherited socketpair ends (no filesystem name). The
data socket speaks QEMU `stream` framing (u32 BE length + frame,
`net/stream_data.c:34`); the QMP socket is used once: the answer to
`qmp_capabilities` means the command line, netdevs included, was
processed, so `start` returns only for a child that is up and raises
`OSError` with its stderr tail otherwise (a refused backend, missing
privilege, timeout, or `close` while starting).

`exit-with-parent` is `PR_SET_PDEATHSIG` on Linux, which follows the
thread that forked, not the process. The child is therefore forked by
the uplink's own owner thread, which then waits for (and reaps) the
child and so lives exactly as long as it: the child dies with the
coordinator process, never with a short-lived thread that called
`attach_uplink` (review finding, U328). QEMU warns `hub 0 with no
nics` (harmless). `-mon` is deprecated in this tree, hence `-object
monitor-qmp`.

**Rules (D47):**

- Off by default: no uplink unless `attach_uplink` is called; the
  backend is always named by the caller, no implicit default.
- Backends: `tap`, `bridge` (Linux), `vmnet-host`/`vmnet-shared`/
  `vmnet-bridged` (macOS); `user` (slirp) only with `slirp=True`;
  every other type (`stream`, `dgram`, `socket`, `passt`, `vhost-*`,
  ...) is `ValueError`. The type is the first option only: QEMU's
  option parser keeps the last `type=`, so a later `type`/`notype`
  key (`tap,type=socket,...`) is refused, as are `id`/`noid` and the
  JSON form. QEMU refuses a backend the host or build lacks.
  `extra_args` are passed as is (trusted caller input).
- At most one active uplink per segment (`ValueError`; no STP); a
  warning when another segment of the coordinator has one. The
  segment has one uplink port index, made by the first successful
  attach and reused by later uplinks (counters cumulative), so
  re-attaching never adds ports or shrinks the per-port D-strict
  buffer share. An uplink that closes (child exit, `EthUplink.close`,
  `Coordinator.close`) takes that port down (entries flushed); a
  child that exits before the segment registers it makes
  `attach_uplink` raise `OSError` and adds nothing.
- Host frames are untrusted: length 1..`max_frame` (else the uplink
  closes), then the forwarding core's invalid/rate/table bounds.
- Stamping: on receipt a new STREAM_DATA with `coord.clock()`; under
  lockstep held with `_TimeMaster.stamp_host()` (the last barrier's
  master time, as a non-participant) and forwarded at the barrier.
  `EthSegment.status()['repeatable']` is False once an uplink was
  attached; a lockstep attach logs a warning. `time_status` is
  unchanged.
- Toward the host: a bounded queue (`max_queue_frames`, 1024) and a
  writer thread; full, not up, empty or over `max_frame` is dropped
  and counted. `max_frame` is at most QEMU's `NET_BUFSIZE` (69632):
  the child's `stream` netdev closes the connection on a longer frame
  (`net_fill_rstate`, `net/net.c`), so a segment with a larger
  `max_frame` loses only that copy (segment `dropped`/`dropped_flood`,
  uplink `tx_dropped`). Teardown: `EthUplink.close`,
  `EthSegment._close` (from `Coordinator.close`) terminate then kill
  the child; teardown is serialised (close and a worker's loss
  detection may race) and never raises (a child that outlives the
  SIGKILL wait is logged).

**Security boundary (framing only; `docs/system/security.rst`):** the
switch and the adapter need no privilege. The host exposure and the
privilege are exactly the backend's in the child: tap via a
privileged parent's fd (`pass_fds` + `tap,fd=N`, `:263-270`) or a
user-owned persistent tap, bridge via the setuid
`qemu-bridge-helper` and its ACL, vmnet via root or an entitlement,
slirp none. Hardening (`-sandbox on`, `-run-with user=`) goes in
`extra_args`. `exit-with-parent` on Linux follows the thread that
called `start`. No vulnerability is classified here.

**Placement:** P2 only. P1 (`SwitchPeer`) gets no uplink: it is
advisory and outside the barrier (D47 open item 2); a P1 composition
can reach the host by linking a switch port to a P2 segment that has
the uplink. Follow-up if wanted.

**Public spelling (approved by D93; the `pyqemu.link.uplink` names are
kept out of `pyqemu.link.__all__` for now, a D50-style export may
follow; `attach_uplink` and `repeatable` are public surface of the
exported `EthSegment`):** `EthSegment.attach_uplink(netdev,
**options)`;
`pyqemu.link.uplink` `EthUplink` (options `binary`, `slirp`,
`pass_fds`, `extra_args`, `max_frame`, `max_queue_frames`,
`start_timeout_s`, `launcher`, `name`; `start`, `send`, `close`,
`status`, `stderr_tail`, `argv`), `check_netdev`, `split_options`,
`netdev_type`, `HOST_BACKENDS`; `EthSegment.status()` key
`repeatable`, uplink port entries with `peer`/`port` None and
`uplink` (`EthUplink.status()`); `mac_table()` entries with
`peer`/`port` None for host MACs.

**Tests** (`tests/pyqemu/test_vswitch_uplink.py`, meson
`pyqemu-vswitch-uplink`, 32 cases): validation (4, always: backends,
later `type=`/`notype`/`noid`/JSON refused, `netdev_type`, argv,
options incl. `max_frame` over `NET_BUFSIZE`); the adapter over a fake
launcher (14, always: traffic both ways with framing and counters,
`on_closed` once also for `close`, send bounds, start from a
short-lived thread (the owner thread forks and outlives it), close
while starting (before and after the QMP answer), a child that
outlives SIGKILL (close logs, never raises), concurrent close and
loss (one SIGTERM), exit at start with stderr, start timeout, launch
error, oversize length, an oversize length kills a child holding
stderr open without waiting a second, child gone, queue full); the
segment with stub peers and a fake child (10: off by default,
forwarding/learning/invalid, one per segment, failed start, child gone
and re-attach on the same index, `Coordinator.close` and
`EthUplink.close` take the port down, a child dying while attaching
raises and adds no port, attach during the teardown window (child
closed, `on_closed` not yet run) raises `already has an uplink` and
succeeds once it has run, a frame over `NET_BUFSIZE` dropped for the
uplink only); one lockstep case (a host frame held to the barrier:
participant gets `5000 + Q` before grant 2, the non-participant `Q`);
with `qemu-system-arm` (3): `user,restrict=on` answers an ARP request
for 10.0.2.2 and the child is reaped at close (`os.kill(pid, 0)`),
the same attached from a thread that exits first, and `bridge` with a
missing helper fails with QEMU's `bridge helper failed` and attaches
nothing. Fail-before (each change undone in the source, then
restored and compared): no lockstep hold fails `test_held_to_barrier`;
no one-per-segment check fails `test_one_per_segment`; forking from
the caller's thread fails the real-QEMU
`test_attach_from_short_thread` (the child dies with the thread); no
start state re-check fails `test_close_while_starting_answered`; no
port-down at close fails `test_close`, `test_user_close`; no
went-away check fails `test_died_while_attaching`; an uncaught
SIGKILL timeout fails `test_kill_timeout`; `_tail_text` before teardown
in `_lost` fails `test_oversize_kills_before_stderr_tail`.

**Not verified:** a real `tap`, `bridge` or vmnet uplink is manual and
unverified (privileged host resources); macOS is untested; throughput
and latency are not measured (no throughput test exists).
**Debt / follow-ups (documented, U495):** no pcap capture;
`time_status` does not report
non-repeatability (only `EthSegment.status()['repeatable']`); a frame
the child sends in the microseconds between `start` returning and the
segment registering the uplink is counted by the uplink (`rx`) but
not forwarded; `extra_args` are trusted caller input, passed
unchecked; P1 `SwitchPeer` has no uplink (section 15 Placement); the
`pyqemu.link.__all__` export of the D93 names is deferred by the user
(2026-12-31), the names stay out of `__all__`.

## 16. U494 record: the first guest NIC on E3 and an EthSegment (D92 Q8 T2)

U494 (2026-12-31, branch `qemu/u494` from `f5f33d05c4`, staged). No C,
wire, schema or public API change; no new dependency. Full record:
`stm32mp1-ethernet.md` section 11.

- **E3 in a pyqemu child:** a `--enable-pyqemu-link` build carries the
  netdev in the extension. The child's hook makes a Unix socket server
  chardev (`Machine.add_chardev(kind='socket', path=...)` in a 0700
  directory) and `Machine.add_netdev('n0', 'x-pyqemu-link',
  chardev=..., auth='none', peer-id=...)`; the coordinator's process
  connects once the child runs, checks the server uid and
  `Coordinator.attach`es a private `SocketTransport`. The child's own
  `Machine.spawn(link=)` socketpair is a separate peer (D55).
- **First guest NIC on E3/EthSegment:** a polled A32 driver programs a
  `stm32mp1-eth` (U491) in the child; its frames reach a stub
  `PeerLink` through an `EthSegment` and the stub's reply comes back
  through RX DMA, byte for byte, stamped with the child's virtual time.
  The DK2 board's NIC joins a segment the same way
  (`construct(eth=x-pyqemu-link)` in a hook; binding and session only).
- **T2 record:** NIC -> E3 -> `EthSegment` -> U328 `EthUplink`
  (`tap,ifname=tap-dk2,...`) with a `launcher=` mock host (ARP and ICMP
  echo responder on the uplink's stream socket): ARP and ping replies
  reach the guest; `repeatable` is False. A real slirp uplink
  (`user,restrict=on,ipv6=off`, `slirp=True`) has a test that skips
  without libslirp (this host). Real tap/bridge: manual
  (`stm32mp1-ethernet.md` 11.4), not run.
- **Finding:** a NIC realized after the netdev starts with its link up
  while the session is idle (QEMU propagates a backend's link state to
  its NIC only on a change; `stream`/`passt` alike); frames sent then
  are dropped (`tx_drop`). Pre-existing; tracked as a store finding
  (orchestrator), options for the user in `stm32mp1-ethernet.md` 11.1.
- **Test:** `pyqemu-link-netdev-child-<target>`
  (`tests/pyqemu/test_link_netdev_child.py`, `link_eth_build.py`).
- **U501 follow-up:** the same test is also registered and run for
  `aarch64-softmmu`; auth/client/TLS and `build(eth=x-pyqemu-link)`
  remain new-API choices, deferred by the user; real tap/bridge T2 and
  slirp T2 stay manual/skipped on this host (`stm32mp1-ethernet.md`
  11.4, 11.6).

## 17. U495 record: U328 review lows and follow-up decisions

U495 (2026-12-31). No new public API; the changes are the `_lost`
teardown ordering and the `status()` docstring, plus tests and docs.

- **`status()` docstring:** `EthUplink.status()` now says `tx_dropped`
  counts empty, over-`max_frame` and queue-full drops (as `send()`
  does), not only a full queue.
- **`_lost` teardown order:** `_lost` now tears the child down before
  `_tail_text()` joins the stderr thread (up to 1 s), so a bad frame
  length no longer keeps the child alive for about a second; the
  stderr tail is read after the child is killed.
  `test_oversize_kills_before_stderr_tail` covers it deterministically
  with a child holding stderr open: when `_tail_text` runs, the child
  is already killed.
- **Teardown-window attach:** an uplink whose state is already
  `closed` but whose `on_closed` has not yet run is still the
  segment's uplink; `attach_uplink` raises `ValueError` (`already has
  an uplink`) during that brief window and succeeds once the port is
  down. Documented here and covered deterministically by
  `test_attach_during_teardown_window`.
- **Decisions:** the user (2026-12-31) accepted the recommendations:
  fix the low docstring/test items, keep the D93 names out of
  `pyqemu.link.__all__` (export explicitly deferred; recorded in
  `pyqemu/link/__init__.py`), and record real tap/bridge/vmnet runs
  as manual and unverified. `time_status` non-repeatability, pcap
  capture and a P1 `SwitchPeer` uplink are not implemented; they stay
  documented as follow-ups/debt in section 15.

**Verification:** `python3 -m py_compile pyqemu/link/uplink.py
tests/pyqemu/test_vswitch_uplink.py`; `./run meson test --no-rebuild
--suite pyqemu pyqemu-vswitch-uplink --print-errorlogs` (32 tests OK,
2 skipped: no slirp in the test binary); `git diff --cached --check`;
`scripts/checkpatch.pl` on the staged diff. Real tap/bridge/vmnet and
macOS remain manual and unverified; throughput is not measured.

## Commands run

All in `/media/2TB/mouse/qemu/qemu-wt-u78` unless noted.

- `sed -n` / `grep -n` over `net/hub.c`, `net/socket.c`,
  `net/stream.c`, `net/stream_data.c`, `net/dgram.c`, `net/net.c`,
  `net/queue.c`, `net/tap-bsd.c`, `net/tap-linux.c`,
  `net/vmnet-common.m`, `net/passt.c`, `net/meson.build`,
  `include/net/net.h`, `qapi/net.json`, `qemu-options.hx`,
  `meson.build`, `qemu-bridge-helper.c`,
  `docs/system/devices/net.rst`, `docs/system/security.rst` → the
  citations above.
- `grep -n` over `pyqemu/link/{link.proto,wire.py,peer.py,coordinator.py,transport.py}`
  and `tests/pyqemu/test_link.py` → E8 `eth` support and relay rules.
- `grep -n -i 'vlan' net/hub.c net/net.c qapi/net.json` → only the
  virtio-net rx-filter fields (`qapi/net.json:1022`, `:1032`), and
  nothing in the hub.
- `grep -rn -i 'macos|darwin' docs/system/devices/net.rst` → no macOS
  host section.
- In `$R`: `find src -iname '*Switch*.cs'`, then `grep -n` over
  `Extensions/Tools/Network/Switch.cs` → learning/flooding/promiscuous
  behaviour, no VLAN.
- Not run: no build, no test, and no macOS host. Throughput and latency
  are `skipped` (nothing implemented).

## References

- [`interconnect-protocol`](interconnect-protocol.md): D6 R2 wire
  contract, `eth` ports, relay, failure, security.
- [`synchronization-design`](synchronization-design.md): modes,
  barrier, late-event rule.
- [`pyqemu-adoption-plan`](pyqemu-adoption-plan.md): L4 media,
  interconnect primitives.
- [`qemu-esp-wifi-bt`](qemu-esp-wifi-bt.md): host bridge and trust
  boundary.
- `.agents/decisions.md`: D1, D5, D6, D7, D9, D21, D33 (amended by
  D52), D46, D47-D56.
- `docs/system/security.rst`, `docs/system/devices/net.rst`, `net/`.
