# User-space L2 vSwitch for instance-to-instance networking (U78)

Store: `qemu:U78` (finding) · Epics: E8 (interconnect), touches E9
(Wi-Fi/BT, D7) and E10 (synchronization, D5) · Decisions read: D1,
D5, D6 (R2 amendment), D7, D9, D21, D46 · Decision signed: D47
(`qemu:D47`, 2026-12-22, user) · Status: **evaluation note and the
signed decision; build now in E8** (section 9; `.agents/decisions.md`
D47). Sections 2-7 keep the evaluated alternatives as context; the
chosen options are marked **D47**. No code exists yet.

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
  first D7 implementation" (`.agents/decisions.md:220-222`).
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
  public API change. **D47 does not approve it**: P1 is built, but its
  originator-timestamp forwarding waits for a separate approval
  (section 9).
- **I** P1 still sits outside the lockstep barrier (section 2.5), so
  in clock-synchronized mode the lockstep-safe placement is P2. How P1
  behaves in lockstep is open (section 9).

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
  event is applied on receipt (`.agents/decisions.md:770-776`).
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
  (`synchronization-design.md:1102`). The implementation must confirm
  this with a test; it has not been measured.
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

How the adapter reaches the tap/bridge backend is an implementation
choice and is still open (section 9). One option is a QEMU child with
`-netdev tap`/`bridge` joined by `hubport` to a `-netdev stream` that
faces the switch. Another is a coordinator-side adapter holding a
passed TAP fd. Either way the privilege stays outside the switch, as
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
  port DOWN or reconnect flushes that port's MAC entries.

### 2.8 Security boundary (framing only, no classification)

- **O** pyqemu runs TCG, the non-virtualization use case; its bugs are
  not QEMU security bugs (`docs/system/security.rst:64-76`;
  `interconnect-protocol.md:474-477`). Nothing here is classified as a
  vulnerability.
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
  None exists today (section 2.1). Which candidate below comes first is
  left to that work, within D21 and D44. A public API or wire change
  it needs still goes to the user.
- **I** D21/G3 candidates for that endpoint:
  - (E1) a stock-child adapter between `-netdev stream,addr.type=fd`
    and an `eth` port: no C change, advisory only (no timestamps);
  - (E2) a Python peripheral NIC with an `eth` `LINK_PORT`: needs
    stream ports for G3 peripherals, a D44 follow-up;
  - (E3) a fork C netdev backend speaking the wire contract with
    `vtime_ns`: new C, the deferred G1-style binding.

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

Store: `qemu:D47`; record: `.agents/decisions.md` D47. The note had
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

**Still open (not approved by D47):**

1. **P1 originator-timestamp forwarding:** a `vtime_ns` parameter on
   `PeerLink.stream_send` (`pyqemu/link/peer.py:653-668`) is a public
   API change and needs separate user approval. Until it is approved,
   a P1 switch stamps its own clock.
2. **P1 in clock-synchronized mode:** the second relay leg sits
   outside the barrier (section 2.5). Whether P1 is refused in
   lockstep, limited to advisory mode, or given a barrier protocol is
   not decided.
3. **V1/V2:** on demand, each with its own approval.
4. **Uplink adapter shape:** a QEMU tap/bridge child joined by
   `hubport`/`stream`, or a coordinator adapter holding a passed TAP
   fd (section 2.6). Also the macOS vmnet entitlement/root handling.
5. **Public spelling:** the coordinator medium/segment API, the switch
   peer class, counters and pcap options. A public spelling goes to
   the user before it is exported, as for U39/U40
   (`interconnect-protocol.md:1551-1563`).
6. **First endpoint choice:** which of E1/E2/E3 (section 6) comes
   first, decided inside the D47 work. A public API or C change it
   needs goes to the user.

The work order is the D47 "On sign-off" entry in
`.agents/decisions.md`. Store nodes for the build are the main
session's to open.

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
- `.agents/decisions.md`: D1, D5, D6, D7, D9, D21, D46.
- `docs/system/security.rst`, `docs/system/devices/net.rst`, `net/`.
