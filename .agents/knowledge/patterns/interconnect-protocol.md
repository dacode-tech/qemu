# Interconnect link protocol (D6 R2)

Store: `qemu:U36` · Epic: E8 · Decisions: D6 (R2 amendment, signed
2026-12-17), D1 (subprocess isolation), D5 (sync semantics), D9
(reference trees), D21 (G3 first), D33 (protobuf runtime; amended by
D52), D47-D58 · Input:
`qemu:U213` (read-only variant comparison, user-reviewed) · Status:
design signed. U37 implements the first slice in `pyqemu/link/` with
the normative schema `pyqemu/link/link.proto`: framing, schema,
handshake, the mmio/mem/gpio/irq/stream ports, PING/PONG, BYE, the
coordinator relay and the section 10 rules for deadlines, seq and
framing faults. U38 adds the Unix-socket and TCP/mutual-TLS
transports, tokens, heartbeat, reconnect as a new session and relay
backpressure. U47 adds the time mechanism (U47 record; D34-D36 signed
2026-12-18). U217 adds the QEMU endpoint: the G3 link ports of a
Python peripheral in a spawned child (U217 record; D44 signed
2026-12-21). U39 adds the first foreign-simulator adapter,
`pyqemu/link/bridge.py`, in front of a stub simulator (U39 record).
U40 adds the fault-injecting transport `pyqemu/link/faults.py` and the
fault-case tests (U40 record). U329 adds the first C endpoint, the
fork's E3 `x-pyqemu-link` netdev behind the default-off
`--enable-pyqemu-link` gate, with a C codec generated from
`link.proto` (U329 record; D49, D51-D56). U333 exports the P1 switch
peer `SwitchPeer` from `pyqemu.link` (D58; U327 record). U334 adds the
coordinator -> peer partner RESET notice and `Port.reset` (U334 record;
D57). Not implemented: the pipe/stdio transport and a conformance suite
a foreign peer runs against a reference peer (see the U37, U38, U47,
U217, U39 and U40 records and "Open choices" below).

Reference-tree abbreviations (behavioural references only, D9):

- `$R` = the Renode tree (`/media/2TB/mouse/qemu/renode`, HEAD
  `9832d72f`, MIT, `$R/LICENSE:1`).
- `$E` = the esp-emu docs/tools mirror (`/media/2TB/mouse/qemu/qemu-esp`,
  HEAD `6dd2ab1`, Apache-2.0, `$E/LICENSE:1-3`).

**O** marks an observed fact with its citation; **I** marks an inference.

## When to use

Before any E8 work (U37-U40), before the E6 Python peripheral gains a
link port (G3), before U101 changes the control path, and before E10
(U45-U47) builds synchronization on the link. The note fixes the layer
split, the wire contract, the message surface, the time-sync mechanism,
topology v0, failure semantics and security posture. It does not fix
U45's synchronization policy values (quantum, pacing, RTC, skew).

## 1. Shape: peer-neutral three-layer stack (variant (b)+(d))

The wire contract is normative. QEMU is one peer kind among several; a
foreign emulator that implements the wire contract is a first-class
peer, not a special case in the machine model.

| Layer | What | Owner | Rule |
|---|---|---|---|
| 1. `Link` API | transport-agnostic Python API in `pyqemu`: handshake and capability/version negotiation, typed ports (register/memory access, IRQ/GPIO events, byte streams), time sync, correlation ids, deadlines, typed errors | U37 | the **reference binding** of layer 2; optional for foreign peers |
| 2. Wire contract | versioned, language-neutral framing plus a protobuf message schema (section 3); independent of QEMU internals | U37 lands the `.proto` | **mandatory** for every peer; proven by the wire conformance suite (U40) |
| 3. Adapters | QEMU adapter (G3 endpoint in a pyqemu child, section 8); direct Python-emulator adapter (in-process `Link` over loopback); later per-simulator adapters (Renode, Verilog; U39) | U37, U39 | an adapter maps one emulator's ports onto layer 2; no adapter adds wire semantics |

What a non-QEMU emulator implements:

- **Required:** the wire contract (framing, schema, handshake, the
  message semantics of the capabilities it advertises, error codes,
  sequence/heartbeat rules) and passing the wire conformance suite.
- **Optional:** the Python `Link` API, only for an emulator that runs
  in process with a Python coordinator or peer.
- **Not required:** QMP, QOM, chardev, or any QEMU header.

Transports are pluggable and carry frames only:

| Transport | Use |
|---|---|
| in-process loopback | direct Python emulators; unit tests |
| `socketpair` | coordinator-to-child default (as the QMP socketpair, `pyqemu/process.py:18-20`) |
| Unix socket | local peers not started by the coordinator |
| TCP + TLS | remote peers (U38) |
| pipe/stdio | a foreign peer started as a filter process |
| QEMU chardev | one binding: a QEMU-side C endpoint reads frames through a chardev backend; the chardev is the transport, not the protocol. E3 (D54, implemented by U329; U329 record) is such an endpoint; G1 is still deferred |

No transport requires HTTP/2. gRPC is deliberately deferred to
`qemu:U215` (section 13).

## 2. Framing

```
[u32 LE frame_len][u16 LE hdr_len][header: hdr_len bytes][payload]
frame_len = 2 + hdr_len + len(payload)      (bytes after the u32)
```

- `header` is one protobuf `Envelope` message (section 3): the common
  header fields plus the typed body.
- `payload` is raw bytes, present only for the message types that
  declare one (`MEM_READ_RSP`, `MEM_WRITE_REQ`, `STREAM_DATA`); every
  other type has an empty payload. Bulk data is never protobuf-encoded.
- Frame cap: `frame_len` ≤ 256 KiB (262 144), the esp-emu precedent
  (O `$E/docs/guides/HOST-INTERFACES.md:127-133`: `[len: u32 LE]`
  frames, "a frame over 256 KiB closes the connection"). A larger memory
  transfer is split by the requester into several requests.
- A frame over the cap, `hdr_len > frame_len - 2`, or a header that
  does not decode closes the transport; the link goes DOWN (section 10).
  No ERROR is sent on a framing fault.
- Byte order is little-endian for the two length words; everything else
  is protobuf or opaque payload.

## 3. Message schema sketch (input for U37's `.proto`)

The normative `.proto` file is `pyqemu/link/link.proto` (U37); where it
differs from this sketch, the file wins (the differences are listed in
the U37 implementation record). Generated code from it is a build
output and is never hand-edited (the D10 rule for generated trees).

```proto
syntax = "proto3";
package pyqemu.link.v1;

enum MsgType {
  MSG_UNSPECIFIED = 0;
  HELLO = 1; WELCOME = 2; REFUSE = 3; BYE = 4; PORTS = 5;
  MMIO_READ_REQ = 10; MMIO_READ_RSP = 11;
  MMIO_WRITE_REQ = 12; MMIO_WRITE_RSP = 13;
  MEM_READ_REQ = 14;  MEM_READ_RSP = 15;    // RSP: raw payload
  MEM_WRITE_REQ = 16; MEM_WRITE_RSP = 17;   // REQ: raw payload
  GPIO_LEVEL = 20; IRQ = 21;                // events, no response
  STREAM_DATA = 22;                         // raw payload, no response
  CLAIM = 30; GRANT = 31; WAITING = 32; CLOCK = 33;
  RESET = 40; PING = 41; PONG = 42; ERROR = 43;
}

enum ErrorCode {
  ERR_UNSPECIFIED = 0;
  ERR_VERSION = 1;       // major mismatch (REFUSE)
  ERR_AUTH = 2;          // credential missing or rejected (REFUSE)
  ERR_UNKNOWN_PORT = 3;  // port id/name not bound in this session
  ERR_BUS_ERROR = 4;     // the target device faulted the access
  ERR_TIMEOUT = 5;       // request deadline expired
  ERR_BUSY = 6;          // peer cannot take the request now
  ERR_CLOSED = 7;        // session closing; request not served
  ERR_INTERNAL = 8;      // peer bug; the message was valid
}

enum PeerKind { PEER_UNSPECIFIED = 0; COORDINATOR = 1; QEMU = 2;
                PYTHON = 3; FOREIGN = 4; }
enum PortKind { PORT_UNSPECIFIED = 0; MMIO = 1; MEM = 2; GPIO = 3;
                IRQ_LINE = 4; UART = 5; CAN = 6; ETH = 7; }
enum Direction { DIR_UNSPECIFIED = 0; IN = 1; OUT = 2; INOUT = 3; }

message Envelope {                // the frame header
  MsgType type = 1;               // must match the body arm
  uint64 seq = 2;                 // per direction, from 1, +1 per frame
  uint64 corr_id = 3;             // request: its id; RSP/ERROR: the
                                  // request's; events: 0
  uint32 port = 4;                // bound port id; 0 = session
  uint64 vtime_ns = 5;            // sender's virtual time at send
  uint32 deadline_ms = 6;         // requests only; 0 = link default
  oneof body {
    Hello hello = 16; Welcome welcome = 17; Refuse refuse = 18;
    Bye bye = 19; Ports ports = 20;
    MmioReadReq mmio_read_req = 21; MmioReadRsp mmio_read_rsp = 22;
    MmioWriteReq mmio_write_req = 23; MmioWriteRsp mmio_write_rsp = 24;
    MemReadReq mem_read_req = 25; MemReadRsp mem_read_rsp = 26;
    MemWriteReq mem_write_req = 27; MemWriteRsp mem_write_rsp = 28;
    GpioLevel gpio_level = 29; Irq irq = 30; StreamData stream = 31;
    Claim claim = 32; Grant grant = 33; Waiting waiting = 34;
    Clock clock = 35; Reset reset = 36;
    Ping ping = 37; Pong pong = 38; Error error = 39;
  }
}

message Capability { string name = 1; uint32 version = 2; }
message Auth { string scheme = 1; bytes credential = 2; } // "none", "token"
message Hello { uint32 major = 1; uint32 minor = 2; PeerKind peer_kind = 3;
                string id = 4; Auth auth = 5; repeated Capability caps = 6; }
message PortDecl { string name = 1; PortKind kind = 2; Direction dir = 3;
                   uint32 width = 4; }      // lines, bus bytes, or 0
message PortBinding { string name = 1; PortKind kind = 2; uint32 id = 3; }
message Ports { repeated PortDecl decls = 1; }
message Welcome { uint32 major = 1; uint32 minor = 2;
                  repeated Capability caps = 3;      // the intersection
                  repeated PortBinding ports = 4; uint64 quantum_ns = 5;
                  string session_id = 6; }
message Refuse { ErrorCode code = 1; string reason = 2; }
message Bye { string reason = 1; }

message MmioReadReq  { uint64 addr = 1; uint32 size = 2; }   // 1,2,4,8
message MmioReadRsp  { uint64 value = 1; }
message MmioWriteReq { uint64 addr = 1; uint32 size = 2; uint64 value = 3; }
message MmioWriteRsp {}
message MemReadReq   { uint64 addr = 1; uint32 len = 2; }
message MemReadRsp   {}                                      // + payload
message MemWriteReq  { uint64 addr = 1; }                    // + payload
message MemWriteRsp  {}

message GpioLevel { uint32 line = 1; bool level = 2; }
message Irq       { uint32 line = 1; bool level = 2; }
message StreamData {}       // + payload; CAN/ETH: one frame per message

message Claim {}
message Grant   { uint64 advance_ns = 1; }
message Waiting { uint64 vtime_ns = 1; }
message Clock   { uint64 events_late = 1; uint64 max_lateness_ns = 2;
                  uint64 events_dropped = 3; }
message Reset   { string reason = 1; }
message Ping    { uint64 nonce = 1; }
message Pong    { uint64 nonce = 1; }
message Error   { ErrorCode code = 1; string detail = 2; }
```

## 4. Handshake, versioning and capabilities

```
peer         -> coordinator : HELLO{major, minor, peer_kind, id, auth, caps}
peer         -> coordinator : PORTS{decls}           (the ports it exports)
coordinator  -> peer        : WELCOME{major, minor, caps ∩, ports, quantum_ns}
                            | REFUSE{code, reason}   then close
```

- **Major must match exactly**; a mismatch is `REFUSE{ERR_VERSION}`.
  Precedents: esp-emu refuses a registration on a `proto_version`
  mismatch and drops everything else the peer sends (O
  `$E/proto/esp_cosim.proto:1143-1160`, `accepted = false`); Renode's
  ExternalControl accepts only an exactly equal protocol version (O
  `$R/src/Renode/Network/ExternalControl/CheckVersion.cs:27-33`).
- **Minor is additive.** The session runs at `min(minor)` of the two
  sides; WELCOME carries the agreed `major.minor`. A minor bump may add
  optional fields, message types gated by a capability, or enum values;
  it never changes the meaning of an existing field. Esp-emu states the
  same rule (O `$E/proto/esp_cosim.proto:52-54`).
- **Unknown optional fields are ignored** (proto3 default). An unknown
  `MsgType` outside the negotiated capabilities is answered with
  `ERROR{ERR_INTERNAL}` for a request and dropped for an event.
- **Capabilities are by name and version** (`"time.lockstep"/1`,
  `"port.mem"/1`, `"route.direct"/1`). WELCOME returns the intersection,
  per name at the lower version. A peer must not send a message type
  whose capability is not in the intersection.
- Nothing but HELLO/PORTS/PING is accepted before WELCOME; anything else
  is dropped and the session is refused.
- Port binding: WELCOME maps each accepted `PortDecl` to a numeric
  `PortBinding.id` used in `Envelope.port`; id 0 is the session. A
  declared port the composition (L4) does not use is not bound; a frame
  for an unbound id gets `ERROR{ERR_UNKNOWN_PORT}`. A later `PORTS` may
  re-announce the table; v0 needs only the initial exchange.

## 5. Message surface

| Group | Messages | Direction | Response |
|---|---|---|---|
| Session | HELLO, WELCOME, REFUSE, BYE, PORTS | section 4; BYE either way | none (BYE closes) |
| MMIO (`mmio` port) | MMIO_READ_REQ/RSP, MMIO_WRITE_REQ/RSP | initiator → target | RSP or ERROR (`bus_error`, `timeout`, `busy`) by `corr_id` |
| Memory (`mem` port) | MEM_READ_REQ/RSP, MEM_WRITE_REQ/RSP | initiator → target | RSP (raw payload on read) or ERROR |
| Lines (`gpio`, `irq` ports) | GPIO_LEVEL, IRQ | source → sink | none: a level event stamped with `vtime_ns` |
| Byte streams (`uart`, `can`, `eth`) | STREAM_DATA | either | none; CAN/Ethernet keep frame boundaries |
| Time | CLAIM, GRANT, WAITING, CLOCK | section 6 | none (WAITING answers GRANT exhaustion) |
| Lifecycle notice | RESET | peer → coordinator | none: "my side reset"; port state reverts to reset values. Not a reset command (section 9) |
| Partner lifecycle notice (D57, U334) | RESET | coordinator → peer | none: "the link partner of this port went DOWN, reconnected or reset"; `Envelope.port` is the recipient's bound port id, `reason` names the event. Not a reset command; peer → coordinator RESET is unchanged |
| Liveness | PING/PONG | either | PONG echoes the nonce |
| Errors | ERROR{code, detail} | either | refers to the request by `corr_id` |

Requests carry `deadline_ms`; the requester fails a request locally
with `timeout` when it expires and discards a late response. Analog
lines are not a v0 port kind; D21 keeps analog/sensor values on per-device
QOM properties (G4).

## 6. Time-sync mechanism (policy is U45/D5)

This section fixes only the mechanism. Quantum size, pacing against
CPU frequency, RTC semantics and skew policy belong to U45
(`synchronization-design.md`, not yet written; D5) and are not decided
here.

- Every message carries the sender's `vtime_ns` (virtual time at send).
- **Advisory mode** (no CLAIM): peers run at their own pace; each peer
  sends CLOCK heartbeats with cumulative `events_late`,
  `max_lateness_ns` and `events_dropped`. An event whose `vtime_ns` is
  already in the receiver's past is applied at the receiver's current
  time and counted late. (D46, U301: every received event is applied on
  receipt, in both modes. One stamped in the receiver's future is
  applied early and is not counted; lateness is measured at the
  application instant, and a pyqemu child passes that instant to the
  peripheral. See the U301 record.) Precedent: esp-emu's advisory
  `ClockSync` and `events_fired_late` (O `$E/proto/esp_cosim.proto:205-243`).
- **Lockstep mode** (capability `time.lockstep`): the coordinator is the
  single time master. It sends CLAIM; from then the peer advances
  virtual time only by GRANT{advance_ns}. Grants are amounts, not
  absolute times, and accumulate. When a peer has used its grants it
  stops in virtual time and sends WAITING{vtime_ns}; it still serves
  port requests at the instant it stands at. The coordinator grants the
  next quantum when every claimed peer is WAITING. Precedent: esp-emu
  `TimeClaim`/`TimeGrant`/`TimeWaiting` (O
  `$E/proto/esp_cosim.proto:509-535`), where a consumer holds the clock;
  here only the coordinator may hold it.
- WELCOME's `quantum_ns` is the value U45's policy supplies; this note
  only reserves the field.
- QEMU-side need (U47): a QEMU peer must stop its virtual clock at a
  grant boundary. QEMU has no such hook outside qtest: `clock_step`
  exists only when `qtest_enabled()` (O `system/qtest.c:727`, `:764`
  for `clock_set`). U47 needs a C virtual-clock hook in the fork; that
  is E10 work under U47, not part of this protocol.
- Each QEMU child has its own virtual clock (O
  `.agents/knowledge/patterns/qemu-global-state.md:508-509`), so
  D5's clock-synchronized mode is an IPC barrier — this exchange.

## 7. Topology v0: coordinator star, relayed data

- Every peer has exactly one session, to the coordinator. The
  coordinator routes port traffic between peers according to the L4
  composition's links (`pyqemu-adoption-plan.md:217`), rewriting port
  ids and `corr_id`s per session.
- One place for authentication, handshake and time mastering; no peer
  address advertisement, NAT traversal or token redemption.
- Reserved: the capability `route.direct` (coordinator-issued tokens for
  direct peer-to-peer data sessions). It is optional in HELLO and not
  required or implemented in v0.
- Tradeoff: relaying costs one extra hop of latency per message and
  coordinator CPU/memory for buffering; a synchronous MMIO read across
  the link pays it twice. In exchange the trust, routing and time
  decisions stay in one process. The direct route is added only if U37/
  U38 measurements show the relay is the bottleneck.
- Multipoint Ethernet (U326, D47): besides point-to-point links the
  composition may attach several peers' `eth` ports to a coordinator
  `EthSegment` (a learning switch, `pyqemu-vswitch.md` section 10).
  The wire is unchanged: each peer still binds one point-to-point
  `eth` port (`PORT_ETH`, `port.stream`, one frame per STREAM_DATA),
  and switching stays a composition concern, not a wire one.
- Host uplink (U328, D47): a segment may have one host-network
  uplink (`EthSegment.attach_uplink`, `pyqemu/link/uplink.py`). It is
  not a session and not a peer: the coordinator talks QEMU's `stream`
  framing to a guest-less QEMU child that owns the host backend. No
  wire change; see the U328 record.

## 8. QEMU-side endpoint and the 1Q track

- **G3 first (D21).** The first QEMU endpoint is an in-process Python
  peripheral (E6, U26-U30) inside a pyqemu child that speaks the link
  over an fd the coordinator passes (a socketpair, as for QMP). E6 is
  implemented (python-peripheral-api.md section 10) and U217 lands the
  endpoint: a peripheral's `LINK_PORTS` are the child's link ports
  (U217 record below).
- **U37 proves the protocol without QEMU:** two Python stub peers over
  socketpair and in-process loopback, through the coordinator. It does
  not pull G1 forward.
- **G1** (a C gpio/link device tapping lines with
  `qdev_intercept_gpio_out`, `pyqemu-adoption-plan.md:315`) stays
  deferred until cross-process GPIO/analog of C devices is needed
  (D44). Its basis is unproven outside qtest: the intercept
  (`hw/core/gpio.c:161`) has qtest as its only in-tree caller
  (`system/qtest.c:360`). When it lands it uses a chardev as its
  transport binding.
- **E3, the first fork `eth` endpoint (D49, D51-D56; implemented by
  U329, see the U329 record and `pyqemu-vswitch.md` section 13).** A fork C `netdev` backend speaking the D6 wire contract
  with `vtime_ns`, exposed as the unstable public QAPI `Netdev` union
  arm `x-pyqemu-link` (options `id`, `chardev`, `peer-id`, `port`
  default `eth`, `auth=none|tls|token`, `token-secret`,
  `heartbeat-ms`); D51 intends it for stock and pyqemu children (U329
  tested stock `qemu-system-arm` only) and it is the fork's first
  QAPI change (D51). Its C codec is generated at build
  time from `link.proto` (protoc descriptor set or an in-tree
  generator) with no protobuf runtime in the C build; build-time
  tooling is needed only when `CONFIG_PYQEMU_LINK` is enabled
  (D52, amending D33's Python-only scope). It stamps
  `QEMU_CLOCK_VIRTUAL` on TX under the BQL and applies frames on RX at
  `qemu_send_packet`, with advisory CLOCK heartbeats and lateness
  counters; no lockstep claim, and D47's non-participant rules still
  apply (D53). It takes a `chardev=` id and reuses existing fd/unix/tcp
  chardevs plus `tls-creds`/`tls-authz`, adding no new transport or
  TLS code in the netdev (D54). It is advisory-only: own peer id, no
  `time.lockstep` offered; the coordinator admits it but never claims
  it; in clock-synchronized mode its frames use the master timeline
  and its `vtime_ns` does not affect ordering; P2 `EthSegment` remains
  the lockstep placement (D55; D47 open item 2 stays open). It is
  behind the default-off fork build gate `--enable-pyqemu-link` /
  `CONFIG_PYQEMU_LINK` and is only compiled into `qemu-system` when
  explicitly enabled; a build with E3 is not TCG-only, so the security
  boundary must be framed accordingly (D56; no vulnerability is
  classified here). U329 implements it with an in-tree generator; TLS
  (`auth=tls`) and pyqemu-child runs are untested.
- **Stock `qemu-system-*` children (1Q track,
  `pyqemu-adoption-plan.md:357`)** expose only stock backends. The QEMU
  adapter can map a serial chardev byte stream to a `uart` port. (I) A
  stock chardev carries no virtual timestamp, so such a port is advisory
  only.
- **QMP and qtest relays are not the protocol.** qtest's GPIO intercept
  serves one device per process (`pyqemu-adoption-plan.md:187`) and is
  a test mechanism (G2).
- Python callbacks run with the BQL held on the thread that entered QEMU
  (D4 as resolved in python-peripheral-api.md section 10). The G3 port
  service (D44) runs on the link threads, not the main loop: a received
  request or event is handed to QEMU by taking the BQL on the link
  reader thread (GIL released while it waits, then BQL, then GIL); what
  a peripheral initiates is queued in its callback and sent by a link
  service thread, so no vCPU waits for a relayed round trip (the
  initiator completion comes back as a callback).

## 9. Control vs data: the U101 boundary

- QMP remains the control channel for QEMU child machines: launch,
  stop, `system_reset`, query. U101 replaced the legacy synchronous
  `QEMUMachine`/`qemu.qmp.legacy` shim in `MachineProcess` with the
  async `qemu.qmp.QMPClient` (the vendored `qemu.qmp` wheel, no new
  dependency), O `pyqemu/process.py:30-56`:
  - one private event loop per machine, in a daemon thread started by
    `start` and joined (bounded) when the process is reaped (`_LoopThread`,
    `pyqemu/process.py:205`); no state shared between machines;
  - the public API stays synchronous and callable from any thread and
    from inside a running asyncio loop (which it blocks for the call;
    `asyncio.to_thread(machine.command, ...)` does not). Only `start`
    forks, so the exit-with-parent main-thread rule applies to `start`
    alone;
  - QMP events are drained as they arrive into the machine's
    `QMPEvents` object (`machine.events`, U317, below): a bounded
    buffer (`max_events=1024`, oldest dropped and counted). The U101
    methods `drain_events()`, `wait_event(name, timeout)` and
    `events_dropped` stay on `MachineProcess` as its synchronous face
    and delegate to it; `wait_event` still returns None at once on a
    machine that is not started or already stopped;
  - `_LoopThread.close()` is bounded (about twice `_TEARDOWN_TIMEOUT`)
    and cancels any caller still pending, which then raises
    `_LoopClosed`;
  - `_QMPClient` overrides `QMPClient._event_dispatch` because the
    library's default listener keeps an unbounded queue and history
    (`pyqemu/process.py:175`). That hook is private to the pinned
    vendored `qemu.qmp` 0.0.6 (`python/wheels/qemu_qmp-0.0.6-*.whl`,
    `qemu/qmp/events.py`); `_QMPClient` refuses to construct if it is
    gone, and `test_qmp_events` checks the default listener stays
    empty. Re-check it whenever the wheel is bumped. The sink is
    `QMPEvents._deliver`, so the event object, not the library, holds
    the only (bounded) backlog;
  - tests: `tests/pyqemu/test_subprocess.py` (`test_qmp_events`,
    `test_inside_asyncio_loop`, `test_commands_from_threads`).
- **Public event API (U313 option C, implemented by U317).**
  `pyqemu.QMPEvents` (`pyqemu/process.py`), one per machine, created
  with it and reached as `MachineProcess.events` or
  `SpawnedMachine.events`; it owns no thread or task and shares nothing
  between machines (D1). Surface:
  - `add_listener(listener, *names)` / `remove_listener(listener)`:
    `listener(event)` gets a shallow copy of every new event (or the
    named ones), buffered or not, on the machine's QMP loop thread; it
    must not block; its exceptions are logged
    (`pyqemu.process`, ERROR) and do not stop delivery. Re-adding
    replaces the names; nothing is replayed; an event being delivered
    goes to the listeners registered when it arrived (one removed
    meanwhile may still get it). The `data` of the copy is shared, not
    copied. From a listener, `drain`, a non-blocking `wait` (timeout
    0 or less) and (un)registration work. Everything that would wait
    for the QMP loop thread raises `MachineError` there instead of
    hanging: a blocking `wait`, `MachineProcess.command`/`hmp`
    (`_LoopThread.call`) and `start`/`stop`/`kill` (refused before
    `_lock`), `SpawnedMachine.qmp`/`close`/`kill`/`_reap`
    (`_refuse_on_loop_thread`). Stop a machine on an event from
    another thread. `_finish`/`_close_qmp` release the waiters in a
    `finally`, so a failed link teardown cannot leave them blocked;
  - `drain()`, `wait(name=None, timeout=None)`: the synchronous face;
  - `await get(name=None, timeout=None)`, `async for e in events`,
    `async for e in events.watch(*names)`: the asyncio face. Waits are
    futures on the caller's loop, woken with `call_soon_threadsafe`
    from the QMP thread; the consumer takes the event itself, so a
    cancelled or timed-out wait loses nothing. Each event goes to one
    consumer (sync or async);
  - `dropped`, `max_events`. `max_events=0` (MachineProcess) buffers
    nothing and counts every event dropped, for listener-only use;
  - end: `wait`/`get` return None and iteration stops when nothing
    matching is buffered and the machine is not running in its
    start/stop sense; `_stop()` (`MachineProcess._finish`,
    `SpawnedMachine._close_qmp`) releases every blocked waiter. A child
    that died unreaped still counts as running; give a timeout.
  Tests: `test_subprocess.py` `test_event_listeners`,
  `test_event_async_iteration`, `test_event_waits_end_at_stop`,
  `test_listener_cannot_stop`, `test_waiters_released_on_failed_teardown`,
  `SpawnedQMPTest.test_events_object`, `test_listener_cannot_close`,
  `test_waiters_released_on_failed_close`; `test_highlevel.py`
  `test_spawn_qmp_close_and_events`.
  U312 moved `SpawnedMachine` onto the same client: `_connect`, `qmp`,
  `close`/`kill`/`_reap` use `_LoopThread`, `_QMPClient` and the shared
  module helpers `_qmp_connect`, `_qmp_execute`, `_close_qmp_link`
  (O `pyqemu/process.py:292-333`; in `pyqemu/board.py`
  `SpawnedMachine._connect`, `_close_qmp`, `qmp`, `close`, `kill` and
  `_reap`), which `MachineProcess` now calls too. Its public
  contract is unchanged (connect within `launch_timeout`, commands
  bounded by `launch_timeout` as the legacy socket timeout was,
  `MachineExited` after the exit grace, `LaunchError` on timeout or an
  alive child, `CommandError`). Its events go into its `QMPEvents`
  (`SpawnedMachine.events`, buffer `_SPAWN_MAX_EVENTS=1024`, drops
  counted; U317 above). U312 briefly exposed that client as
  `.endpoint`; U316
  retired the property (U316 in `decisions.md`): the client is
  pyqemu's private `_QMPClient` on the machine's private loop, and
  nothing public hands it out.
  Tests: `test_subprocess.py` `SpawnedQMPTest` (stock QEMU adopted by a
  `SpawnedMachine`, no extension) and the fakes in `test_highlevel.py`.
  No `qemu.qmp.legacy` import remains in `pyqemu/`.
- The D6 link carries inter-instance data, ports, IRQ/GPIO and time. It
  does not replace QMP lifecycle control; its RESET is a notice, not a
  command.
- Foreign emulators are controlled through their Python adapter/API,
  not QMP.
- Consequence: a spawned machine has no `.endpoint` (removed by
  U316). QMP control is `SpawnedMachine.qmp()`; link data goes through
  the caller's `Link`, addressed by the child's `.peer_id`, so the D6
  link sits beside QMP, not in its place. QMP events are
  `SpawnedMachine.events` (`pyqemu.QMPEvents`, U317).

## 10. Failure semantics

| Condition | Effect |
|---|---|
| request deadline expires | requester raises `timeout` locally; a late RSP is discarded and counted |
| no PONG/traffic for the heartbeat window | link DOWN; outstanding requests fail `closed` |
| duplicate `seq` (≤ last seen) | frame discarded and counted |
| gap or reorder in `seq` | link DOWN (stream transports do not reorder; v0 has no retransmission) |
| framing fault (section 2) | transport closed, link DOWN |
| link DOWN while in lockstep | fatal to the run: the coordinator stops every peer (QMP or adapter) and reports the failure |
| link DOWN in advisory mode | the port is detached; the run continues and reports it |
| reconnect | a new session: HELLO again, new `seq` from 1, no state replay; port state restarts from reset values |
| a peer's DOWN, reconnect or RESET notice (D57, U334) | the coordinator sends RESET to each point-to-point link partner's bound port (`Envelope.port` = the partner's port id; reason `partner <peer>/<port> down\|reconnect\|reset: ...`); a segment port is flushed by its segment instead; a first attach sends none |

Heartbeat interval and miss count are U38 link configuration, not
fixed here; the U38 record states the rule and the defaults (1000 ms,
3 misses).

## 11. Security

- pyqemu runs TCG only on a stock build. TCG is the non-virtualization
  use case and outside QEMU's security boundary (O
  `docs/system/security.rst:64-76`). A link flaw is therefore not a
  QEMU security bug, but it is still a host-exposure risk. A build
  with E3 (`CONFIG_PYQEMU_LINK`, D56) is not TCG-only; frame the
  security boundary accordingly. No vulnerability is classified here.
- A link endpoint can drive memory, IRQs and time of a machine, so treat
  it as privileged as the monitor console (O
  `docs/system/security.rst:297-318`: equivalent to the QEMU user's
  privileges; the backend must resist unauthorized connections and
  MITM).
- Defaults: socketpair or Unix socket (filesystem permissions), auth
  scheme `none` allowed only there.
- TCP requires TLS plus an authorization policy. QEMU-side precedent:
  chardev `tls-creds`/`tls-authz`, where a missing authz denies by
  default (O `qapi/char.json:241-247`, `chardev/char-socket.c:845-848`).
  Coordinator side: Python stdlib `ssl` with client certificates; the
  `token` auth scheme carries a coordinator-issued secret for peers
  started out of band.
- Both references are open by default and are not copied (D9):
  Renode's ExternalControl binds `IPAddress.Any` (O
  `$R/src/Renode/Network/ExternalControl/ExternalControlSocket.cs:191`);
  esp-emu's co-simulation socket authenticates nothing (O
  `$E/docs/guides/HOST-INTERFACES.md:139-141`).

## 12. Testing and conformance (U37, U40)

- U37 first: two stub peers over socketpair and loopback, through the
  coordinator; handshake, one port of each kind, an ERROR path, BYE.
- A minimal pure-Python reference peer plus a wire conformance suite
  that runs without QEMU: framing limits, the handshake matrix (major
  mismatch, minor skew, unknown fields, unknown capabilities, bad
  auth), every request/response pair, every ERROR code, seq duplicates
  and gaps, deadlines, heartbeat loss, lockstep grant accounting.
- A fault-injecting transport wrapper: drop, duplicate, reorder, delay,
  disconnect and bad auth, usable over any transport.
- A foreign peer is conformant when it passes the wire suite against
  the reference peer; the Python `Link` API is not part of that test.

## 13. Alternatives considered (U213)

| Variant | Why not |
|---|---|
| (a) D6 literal: QEMU chardev/transport first, per-simulator adapters | protocol logic sits in fork C; a foreign peer has to match QEMU internals |
| (c) standard stack: gRPC | new `protobuf`/`grpcio`/`grpcio-tools` dependencies and an HTTP/2 transport (TCP/UDS only); deferred to `qemu:U215`, which needs user approval before any dependency is added |
| (c) JSON-RPC | close to P1 but no schema/codegen; text framing for bulk memory |
| (c) CBOR | needs `cbor2`, a new dependency, and no schema |
| **(b)+(d) with P1** | chosen: peer-neutral layers, protobuf as the normative schema over the minimal frame, pluggable transports |

## 14. Consequences and next work

| Node | Consequence |
|---|---|
| U37 | lands the `.proto`, the `Link` API, the loopback/socketpair transports and the coordinator relay; proves them with two stub peers. A real QEMU endpoint needs G3/E6 |
| U217 | the G3 endpoint (D44): Python peripheral IRQ outputs and `LINK_PORTS`, the link-thread BQL hand-off, a register access and an interrupt between two spawned children (U217 record) |
| U38 | TCP/TLS transport, deadlines, heartbeat, reconnect-as-new-session; Python stdlib only, no new dependency under P1 |
| U39 | (landed for a stub simulator on `PeerLink`, by user decision: U39 record) the first foreign adapter is a wire-spec implementer. Behavioural references: Renode ExternalControl (`$R/src/Renode/Network/ExternalControl/ICommand.cs:17-32`) and CoSimulationPlugin (`$R/src/Plugins/CoSimulationPlugin/Connection/Protocols/ActionType.cs:11-46`), esp-emu co-simulation (`$E/proto/esp_cosim.proto`); licences MIT and Apache-2.0, D9 applies. Verilator needs a small C shim speaking the wire contract |
| U40 | fault-injection transport and the fault-case tests landed (U40 record); the foreign-peer conformance suite against a reference peer is still open |
| U101 | async QMP control client for `MachineProcess` (landed); link endpoint beside QMP (section 9) |
| U45/U47 | only the time mechanism is fixed (section 6); U47 adds the C virtual-clock hook |
| U215 | optional gRPC binding over the same schema, later, with approval |

## U37 implementation record

**Schema fixed by U37** (`pyqemu/link/link.proto`, package
`pyqemu.link.v1`, major 1 minor 0):

- Field numbers and the `Envelope` layout are the sketch's: common
  fields 1-6, body `oneof` arms 16-39; `deadline_ms` stays in the
  `Envelope` (field 6) and is the time left to answer. The coordinator
  forwards a request's `deadline_ms` unchanged (0 becomes its own
  default) and keeps the relayed entry until then; it does not subtract
  its own queueing time.
- Enum values carry a per-enum prefix because proto3 enum values share
  the package scope: `MSG_*`, `ERR_*`, `PEER_*`, `PORT_*`, `DIR_*`
  (e.g. `MSG_HELLO`, `PEER_QEMU`, `DIR_IN`). `Hello.id` is
  `Hello.peer_id`.
- Error taxonomy review: two codes are added, `ERR_MALFORMED = 9` (the
  frame decoded but the message is invalid: type/body mismatch, field
  out of range, payload on a type without one, handshake order) and
  `ERR_UNSUPPORTED = 10` (type unknown or not negotiated, operation
  does not fit the port's kind or direction, or the target serves no
  such operation). `ERR_INTERNAL` keeps "peer bug on a valid message";
  an unknown request type is therefore `ERR_UNSUPPORTED`, not
  `ERR_INTERNAL` as section 4 says. REFUSE uses `ERR_VERSION`,
  `ERR_AUTH`, `ERR_MALFORMED` (handshake order, empty peer id, empty or
  repeated port names), `ERR_BUSY` (peer id in use) and `ERR_CLOSED`
  (the coordinator is closing). A code outside v1 travels as its
  number (proto3 enums are open; the Python API spells it `ERR_<n>`);
  an unknown code name to be sent becomes `ERR_INTERNAL`. `ERROR.detail`
  and `REFUSE.reason` are cut to 1024 bytes.
- Frame cap review: 256 KiB kept. Added rule: every payload is
  1..131072 bytes (128 KiB: `MAX_MEM_CHUNK` for `MEM_READ_REQ.len` and
  the `MEM_WRITE_REQ` payload, `MAX_STREAM_CHUNK` for `STREAM_DATA`),
  else `ERR_MALFORMED` (a request) or dropped (an event). With the
  bounded strings, the half-cap margin guarantees that a relay's
  rewrite of `seq`, `corr_id` and `port` can never push a valid frame
  over the cap. `PeerLink.mem_read`/`mem_write` and UART `stream_send`
  split larger transfers; a CAN/Ethernet frame keeps its boundary and
  must fit. MMIO `size` is 1, 2, 4 or 8 and a write `value` must fit
  it.
- A response must have the type the request expects (or be ERROR).
  The coordinator answers a wrong-typed relayed response with
  `ERR_MALFORMED` to the requester; `PeerLink` raises `MalformedError`
  for one it receives.
- Refinements of section 4/5 rules: an event (GPIO_LEVEL, IRQ,
  STREAM_DATA, RESET, time messages) never draws an ERROR — an invalid
  or unroutable event is dropped and counted, including one for an
  unbound port id; requests get `ERR_UNKNOWN_PORT` as section 4 says. A
  line index at or over the port's width is dropped. PING is a request
  (non-zero `corr_id`), PONG echoes `corr_id` and nonce, and PING is
  accepted before WELCOME on both sides.
- Capabilities served: `port.mmio`, `port.mem`, `port.gpio`,
  `port.irq`, `port.stream` (UART/CAN/ETH), all version 1. A declared
  port binds only if its kind's capability is in the intersection and
  the composition links it. `time.lockstep` and `route.direct` stay
  reserved; CLAIM/GRANT/WAITING/CLOCK are in the schema and dropped by
  this implementation (U47 later implements `time.lockstep`: see the
  U47 record below).

**Relay (section 7) as implemented** (`pyqemu/link/coordinator.py`):
the composition is `Coordinator.connect(peer_a, port_a, peer_b,
port_b)`, point-to-point, declared before either peer attaches. Linked
ports bind when kind and width match and the directions allow traffic
one way. A relayed request gets a fresh `corr_id` of the target
session and the request's deadline; the coordinator answers a request
it cannot route with `ERR_UNKNOWN_PORT`, `ERR_UNSUPPORTED` or
`ERR_CLOSED` (linked peer not attached, its WELCOME not yet sent, or
DOWN before answering), and with `ERR_INTERNAL` if a frame cannot be
sent on toward the target. A failure to deliver to the target never
takes the requester's session DOWN. The originator's `vtime_ns` is
kept on relayed frames.

**API and threading** (`pyqemu/link/`): synchronous, one reader thread
per session; handlers run on it and must not issue a request on the
same link (`LinkError` instead of a deadlock); a handler's
`RemoteError` subclass answers with its code, a `LinkDown` (another
session's, e.g. of a nested request) answers `ERR_CLOSED`, and any
other exception is caught at the link boundary and answered
`ERR_INTERNAL`; only this session's own transport failure takes it
DOWN. A frame this side cannot send (over a cap) is counted and logged,
not a reason to go DOWN. WELCOME is checked: same major, minor not
above the HELLO's, capabilities a subset of the offer, bindings of
declared ports with unique non-zero ids. Auth
scheme `none` is accepted only on private transports (socketpair,
loopback); `token` compares a coordinator secret.

**Protobuf setup (D33 work order; its Python-only scope is amended by
D52 for the E3 build-time C codec):**

- Runtime: the `[pyqemu]` group of `pythondeps.toml`, `protobuf`
  accepted `>=5.29.0`, installed `7.37.0`. It is opt-in: `meson
  compile pyvenv_pyqemu_group` (`pyvenv/meson.build`) installs it into
  the build venv, from PyPI unless a system package satisfies the
  group. Nothing depends on that target, so configure, the build and
  `make check` never fetch it; the link test skips (77) without the
  runtime and runs whenever the venv has it.
- Codegen: `pyqemu/link/meson.build` runs `protoc` (>= 3.20, optional)
  into `<build>/pyqemu/link/link_pb2.py` (`meson compile
  pyqemu-link-schema`, not built by default). Outside meson: `protoc
  -I <src> --python_out=<gendir> <src>/pyqemu/link/link.proto`.
  `pyqemu.link.load_schema(<gendir>)` or `PYQEMU_LINK_GENDIR` loads it.
- The runtime must be at least as new as the protoc release that
  generated the module. On Python 3.14.4 with protoc 3.21.12 output the
  link test passes under runtime 7.37.0, 6.33.6 and 5.29.6; 4.21.12,
  4.25.9 and 5.26.1 fail to import the module (`TypeError: Metaclasses
  with custom tp_new are not supported`), hence the `>=5.29.0` floor.

**Test:** `tests/pyqemu/test_link.py`, meson test `pyqemu-link` (suite
`pyqemu`): two stub peers through the coordinator over socketpair and
loopback — handshake, mmio, mem (multi-chunk), gpio, irq, uart, CAN,
Ethernet, stream chunking and the near-cap relay case, ERROR paths
(bus error, handler exceptions including another link's `LinkDown`,
codes outside v1, malformed, unknown port, wrong kind, deadline/late
response, relay send failure), PING, BYE — plus refusals (version,
auth, busy), minor/capability negotiation, a counterpart absent, DOWN
mid-request or not yet WELCOMEd, a wrong-typed response (relayed and
direct), PING before HELLO/WELCOME, WELCOME validation, framing faults
(no ERROR sent) and seq duplicate/gap. It skips (77) only without the
protobuf runtime, `qemu.qmp`, or (standalone, no `--gendir`) protoc.

## U38 implementation record

User-approved scope (2026-12-18): Unix-socket and TCP/TLS transports,
pipe/stdio deferred; stdlib `ssl` only, mutual TLS on TCP, optional
coordinator-issued tokens, no unauthenticated TCP, `none` only on
private transports; configurable heartbeat, default 1 s / 3 missed
PONGs; bounded relay without cross-session blocking. No new
dependency, no QEMU C/QAPI change, no wire schema change (one comment
in `link.proto`). **Status: the public spelling below (the `tls` scheme
string, the CN = peer id rule, `require_token`, the token lifetime, the
new keyword arguments and fields) was approved by the user on
2026-12-18.**

**Transports** (`pyqemu/link/transport.py`):

- `UnixListener(path, mode=0o600, backlog=16)` (`.path`, `.private`),
  `unix_connect(path, timeout=5.0)`. The socket file gets `mode`; an
  existing path is an `OSError`, never replaced; `close()` unlinks it if
  it is still the listener's inode. Privacy follows the mode:
  - owner-only `mode` (no group/other bits, the default) on a host with
    `SO_PEERCRED`: `private` is True; every connection's peer uid
    (`struct ucred`, unpacked as `iII`) must equal the coordinator's,
    else it is closed at accept (`stats['rejected']`; this also closes
    the bind-to-chmod window); auth `none` is accepted;
  - any other `mode` (e.g. 0660 for a group), or no `SO_PEERCRED`:
    `private` is False, no uid check, and the peer must present a token
    (`none` and `tls` are refused).
- `TlsListener(host, port, context, handshake_timeout=10.0,
  backlog=16)` (`.address` is the bound `(host, port)`; port 0 picks
  one), `tls_connect(host, port, context, server_hostname=None,
  timeout=5.0) -> TlsTransport`. Supplied contexts are validated, so
  none is weaker than the two constructors below build: `TlsListener`
  raises `ValueError` unless the context is a `PROTOCOL_TLS_SERVER`
  context with `CERT_REQUIRED` and `check_hostname` off, `tls_connect`
  unless it is a `PROTOCOL_TLS_CLIENT` context with `CERT_REQUIRED` and
  `check_hostname` on; both refuse a `minimum_version` below TLS 1.2
  (the stdlib default `MINIMUM_SUPPORTED` included) and a
  `handshake_timeout`/`timeout` that is not a finite number above 0.
  There is no plaintext TCP transport. Bind the address peers dial, not
  a wildcard.
- `tls_server_context(certfile, keyfile, cafile)`,
  `tls_client_context(cafile, certfile, keyfile)`: stdlib
  `ssl.SSLContext`, TLS 1.2 minimum, `CERT_REQUIRED` both ways, the
  client checks the server name.
- `TlsTransport` is non-blocking with one lock around every TLS call
  (an `ssl` socket must not be read and written by two threads at
  once); `close()` sends no `close_notify` (it could block on a peer
  that does not read). `Transport.identity` is the subject CN of the
  peer's verified certificate (None unless exactly one CN).
- Readiness waits (a listener's accept, a `TlsTransport` read or write
  that would block) use a fresh `select.poll` object per wait, so any
  descriptor number works and a concurrent reader and writer share no
  state; a TLS wait lasts at most 0.1 s, so a `close()` from another
  thread is seen even if it does not wake the wait (it also shuts the
  socket down, which does). Without `select.poll` (Windows) the
  fallback is `select.select`, limited to `FD_SETSIZE` descriptors;
  that path is untested.
- `Coordinator.listen(listener)` accepts in a thread
  (`link-listen-<n>`); each handshake runs in its own thread
  (`link-accept`). Pre-authentication bound: at most 16 handshakes in
  progress per listener, each at most `handshake_timeout` (more
  connections are closed at accept, `stats['rejected']`); there is no
  per-address limit. Only a failed TLS handshake (`ssl.SSLError`,
  raised as `TlsError`) is `stats['tls_failed']`; any other rejection
  is `stats['rejected']`: an `OSError` (a reset before TLS, the
  handshake timeout, the listener closed — also an `ssl.SSLError` once
  `close()` aborted the handshake), a `LinkError` (a Unix peer's uid)
  or an unexpected exception (logged with its traceback). Every failure
  closes the connection, frees the handshake slot and leaves no
  session; the accept loop logs and retries on any exception from
  accept, so it does not end before `close()`. `Coordinator.close()`
  stops the accept loops (which re-check the closed flag before
  starting a handshake thread), closes the listeners, and
  `TlsListener.close()` aborts the handshakes in progress.
- Errors: `TlsError(LinkDown)` from `tls_connect` for a failed TLS
  handshake (certificate check, alert, or no handshake within
  `timeout`), from a listener's handshake that failed with an
  `ssl.SSLError` (`Listener.accept`; a listener's other failures raise
  their `OSError`), and from `PeerLink.start`
  when the session ended on an `ssl.SSLError`. A TCP connect failure
  before TLS is a plain `OSError`. With TLS 1.3 the client handshake
  completes before the server checks the client certificate, so a
  rejected client certificate shows at the peer as `LinkDown` (often
  `TlsError`) at the first read, not in `tls_connect`.

**Certificate layout, authorization, tokens:**

- One coordinator CA. It signs the coordinator's server certificate
  (subjectAltName = the address peers dial; `extendedKeyUsage
  serverAuth`) and one client certificate per peer whose subject CN is
  the peer id (`extendedKeyUsage clientAuth`). Peers trust only that CA.
- HELLO authentication, in this order (each failure is REFUSE
  `ERR_AUTH`):
  1. on a TLS transport the client certificate's single subject CN must
     equal `HELLO.peer_id`, whatever the scheme (fixed authorization
     rule, no policy file; composition still decides which ports bind);
  2. `Coordinator(require_token=True)`: on a transport that is not
     private (TLS, a shared Unix socket) the scheme must be `token`, so
     a certificate holder cannot skip the token with `tls`. Privacy is
     the transport's own (`Transport.private`): `attach(...,
     allow_none=True)` can admit `none` on a shared transport only when
     no token is required, and never lifts `require_token`;
  3. scheme `none`: private transports only (socketpair, loopback, an
     owner-only Unix socket); `tls` (new scheme string, `credential`
     empty): TLS transports only; `token`: a valid token; any other
     scheme is refused.
  TCP is always mutual TLS, so a token adds to the certificate and
  never replaces it. `require_token` defaults to False (approved scope:
  tokens are optional).
- Tokens: `Coordinator.issue_token(peer_id, ttl_ms=60000) -> bytes` (32
  bytes from `secrets`), valid for one HELLO of that peer id within
  `ttl_ms`; the first HELLO whose token check sees it consumes it,
  accepted or not (a REFUSE at step 1 or 2 comes earlier and consumes
  nothing); a reconnect needs a new token. The U37 static
  `Coordinator(token=...)` is kept unchanged (any peer id, no expiry)
  for compatibility.

**Heartbeat and deadlines** (`endpoint.py`):

- Rule: from WELCOME (sent or received) the endpoint sends a PING every
  `heartbeat_ms`, and takes the session DOWN (`heartbeat: no frame
  received for ...`) as soon as no frame of any kind (a PONG or any
  other traffic) has been received for `heartbeat_ms *
  heartbeat_misses`. Defaults 1000 ms and 3 (the approved "3 missed
  PONGs" when nothing else arrives); `heartbeat_ms=0` disables it. DOWN
  fails outstanding requests with `LinkDown` and relayed ones toward
  the dead peer with `ERR_CLOSED` (section 10).
- Scheduling: one housekeeping thread per endpoint sleeps until its
  earliest due check and is woken early when the schedule changes. For
  a coordinator session that is the earliest of the next heartbeat
  check, the handshake deadline and the earliest relay expiry, so none
  waits for the heartbeat interval.
- The checking thread never writes to the transport. A session queues
  its PING (waiting for its send lock, which is held only for queue
  operations, never across a transport write); a peer hands it to a
  pinger thread (`link-<id>-ping`) that
  skips it (`stats['ping_skipped']`) when another thread holds the send
  lock or the previous PING is still being written. A send blocked on a
  frozen coordinator (an application's or a PING's) therefore cannot
  stop the idle check, and the DOWN closes the transport, which releases
  the blocked send.
- Time the reader spends in a handler does not count as silence: the
  end of a dispatch restarts the idle clock and no DOWN is taken while
  a dispatch runs, so a slow handler does not end its own session; the
  PINGs continue, so the other end sees traffic.
- Heartbeat PINGs are fire-and-forget: `nonce` = `corr_id` from the
  session's request allocator (the coordinator's relay allocator), and
  a PONG nobody waits for is counted `stats['pong']`, not `late`. A
  coordinator session accepts a PONG in any state, also before HELLO;
  a peer accepts one before WELCOME. Neither side PINGs before WELCOME.
- Handshake deadline: `Coordinator(handshake_timeout_ms=10000)` from
  attach to WELCOME; the peer side keeps `PeerLink.start(timeout)`.
- Request deadlines are the requester's (`LinkTimeout`, as U37). The
  relay caps a forwarded deadline at `max_deadline_ms` (default 60000)
  and drops the entry when it expires. Only when the cap cut the
  requester's deadline does it answer `ERR_TIMEOUT` ("relayed request
  expired"), at expiry or at the late answer; otherwise the requester
  times out by itself.

**Reconnect:** `PeerLink.reconnect(transport, auth=None, timeout=5.0)
-> PeerLink`, only once the session is DOWN (`LinkError` otherwise): a
new `PeerLink` with the same peer id, ports, handlers and settings, new
HELLO, `seq` from 1, nothing replayed; the old object stays DOWN. The
coordinator detaches the old session at DOWN (and calls
`Coordinator(on_down=...)(peer_id, reason)`), so the peer id is free
again and the linked ports bind as before; a HELLO for a peer id whose
old session is not yet DOWN is still REFUSE `ERR_BUSY` (no takeover).
The coordinator holds no port state, so "port state restarts from reset
values" means fresh bindings, counters, `seq` and `corr_id`s; emulator
state is the adapter's.

**Relay backpressure** (fixes the U37 open choice): each coordinator
session sends through a queue drained by its own writer thread
(`link-coord-<n>-tx`); no reader writes to another session's
transport. Limits: `Coordinator(max_relay=1024)` relayed requests
outstanding per target and `max_queue_bytes=4 MiB` queued per target
(minimum `MAX_FRAME + 4`); past either a request gets `ERR_BUSY` and an
event is dropped (`stats['dropped']` of the source,
`stats['backpressure']` of the target). Frames past the check (answers,
PONGs, ERRORs) may fill a queue to `2 * max_queue_bytes`; beyond that
the session goes DOWN (`send queue over ...`): its peer does not read.
At DOWN the writer gets 0.25 s to flush (REFUSE, BYE), then the rest is
dropped. `Endpoint.backlog` exposes the queued bytes. Loopback stays
unbounded underneath, but the coordinator queue bounds it. Peers still
send synchronously; they cannot deadlock with the coordinator because
its readers never block.

**Other changes:** `PeerLink.start` sends HELLO and PORTS in one
transport write (`Endpoint.send_frames(frames, blocking=True) -> bool`),
so a REFUSE after HELLO is read rather than lost to a failing PORTS
write; an endpoint starts its reader thread last, so its writer exists
at the first frame (a same-instant REFUSE was otherwise dropped).
Threads: a coordinator session runs three (reader, writer, tick), a
peer three with the heartbeat on (reader, tick, pinger) and two
without it (the tick thread exits at once).

**Public spelling added** (`pyqemu.link` exports): `UnixListener`
(`.path`, `.private`), `unix_connect`, `TlsListener` (`.address`),
`tls_connect`, `TlsTransport`, `tls_server_context`,
`tls_client_context`, `Listener`, `TlsError`; `Transport.identity`;
`Coordinator(on_down=None, heartbeat_ms=1000, heartbeat_misses=3,
handshake_timeout_ms=10000, max_relay=1024,
max_queue_bytes=4194304, max_deadline_ms=60000,
require_token=False)`, `Coordinator.listen(listener)`,
`Coordinator.issue_token(peer_id, ttl_ms=60000)`;
`PeerLink(heartbeat_ms=1000, heartbeat_misses=3)`,
`PeerLink.reconnect(transport, auth=None, timeout=5.0)`;
`Endpoint.backlog`; auth scheme string `tls`. U37 calls keep their
meaning.

**Divergences from sections 1-14 and the U37 record:** the coordinator
accepts PONG in any session state (section 4 lists HELLO/PORTS/PING
before WELCOME), the peer before WELCOME; the relay caps deadlines,
and answers `ERR_TIMEOUT` when the cap cut one (U37 forwarded deadlines
unchanged); outstanding requests fail at heartbeat DOWN with the local
`LinkDown`, the API's spelling of section 10's `closed`; a new auth
scheme string `tls`; a shared-mode Unix socket is not private.

**Test:** `tests/pyqemu/test_link_net.py`, meson test `pyqemu-link-net`
(60 cases): the U37 scenario plus a reconnect over an owner-only Unix
socket and over TCP/mutual TLS via `Coordinator.listen`; a 0660 Unix
socket (`none` refused, token accepted) and a peer of another uid
(rejected; simulated by changing the listener's expected uid); missing,
rogue and wrong-CN client certificates, untrusted server and wrong
name, `none` and `tls` on the wrong transport, supplied contexts that
do not authenticate, have a TLS floor below 1.2 or are the other
side's, non-positive timeouts; a silent client's handshake timeout
counted `rejected`, not `tls_failed`; an unexpected error after the
handshake, 20 times (more than the 16 slots), closing the connection
and freeing its slot each time; a listener and a TLS pair on
descriptors at or above 1024 (dummy descriptors held, skipped if the
limit does not allow it), the TLS pair moving 4 MiB and its idle reader
using under 0.5 s of CPU in 1 s; `require_token` against `tls` and against an
`attach(allow_none=True)` override; token binding, single use (one
token survives a CN refusal and is then accepted) and expiry; `close()` aborting a silent TLS handshake; heartbeat
(healthy, slow handler, mute coordinator, mute peer, a send blocked on
a frozen coordinator), handshake timeout and relay expiry far below the
heartbeat interval, deadline cap; reconnect (new session, seq reset, no
replay, a token reconnect); a muted target (no reader blocked,
`ERR_BUSY`, dropped events), the relay table bound and expiry, and a
muted requester past the hard queue bound. The TLS cases make a
throwaway PKI with the `openssl` command and are skipped without it or
when it fails. Timing bounds are generous upper bounds: waits are
bounded by `SLOW` = 4 s against 30 s deadlines, and the relay-table
case holds its four requests with 8 s deadlines. Event counts are
waited for, not slept for: the healthy-heartbeat case waits for more
than three PINGs and PONGs at every end with a 3 s DOWN window
(30 ms x 100), and the reconnect case closes the peer once its slow
handler has been entered. Two cases still keep a 150 ms heartbeat
window at an end that must stay up, so a stall longer than that could
fail them: the slow-handler case at the peer running the 0.4 s handler
(no DOWN is taken during the dispatch, the window matters only before
and after it; the other ends have 2 s), and the mute-peer case at the
requesting peer. Negative checks, run by
patching the U38 code in a test process (not against the U37 tree):
with the session queues disabled (direct sends, as U37 did)
`test_muted_target` hung for more than 20 s; with the PING sent from
the tick thread under the send lock (the first U38 version)
`test_blocked_send` failed, the blocked send never ending. Against the
review-time `transport.py` and `coordinator.py` (`select.select`
waits, unvalidated contexts, an unguarded handshake thread) the
review-fix cases fail: the high-descriptor accept with `ValueError:
filedescriptor out of range in select()`, the idle TLS reader with
0.99 s of CPU in 1 s, the context checks with no `ValueError`, the
handshake timeout counted as `tls_failed` instead of `rejected`, and
the repeated wrap failure leaking slots until a later peer got no
WELCOME.

## U47 record (time mechanism)

U47 (2026-12-18, branch `qemu/u47`, staged) implements section 6
without a schema change; the policy and the numbers are in
[`synchronization-design`](synchronization-design.md) section 13, the
QEMU side in [`virtual-clock-hook`](virtual-clock-hook.md) section 13.
Signed by the user on 2026-12-18 (synchronization-design.md 13.1):
D34, the claim gate's `claim_timeout_ms` deadline runs from the start
of the first `Coordinator.run_until()`; D35, the stop on lockstep
failure stays a coordinator BYE plus each child's self-SIGTERM; D36,
the U47 public spelling as recorded there.

- Capability: `wire.TIME_CAPS` (`time.lockstep`/1) is offered in
  addition to `wire.CAPS` only by a `Coordinator(sync=SyncPolicy())`
  (`clock_synchronized`) and by a `PeerLink(vclock=...)`, so the U37/U38
  endpoints negotiate exactly what they did.  `wire.TIME_TYPES` names
  CLAIM, GRANT, WAITING and CLOCK; all are events on port 0, dropped
  and counted (`stats['time_dropped']`) where they are not served.
  Since U46 a CLOCK is never dropped by a coordinator: one without a
  policy counts it in the session's `stats['clock']`, a lockstep one
  records a non-participant's counters under `time_status()['others']`,
  a performance one observes it (synchronization-design.md section 14).
- WELCOME carries the applied `quantum_ns` (0 without a lockstep
  policy); the lockstep coordinator's clock is its granted master time.
- Directions as section 6: CLAIM and GRANT coordinator to peer, WAITING
  and CLOCK peer to coordinator.  A peer reports a lockstep fault (a
  GRANT before CLAIM, a refused grant, a failed hook) as BYE with the
  reason; there is no new message or error code.
- Section 10's "link DOWN while in lockstep" is implemented as BYE to
  every participant plus the peers' own stop on DOWN (synchronization-
  design.md 13.4); a reconnect of a lockstep `PeerLink` is refused.
- Not changed: `link.proto` (its `Welcome.quantum_ns` comment still
  says "reserved ... 0"; the schema is normative, so the comment is left
  for a schema review), framing, relay, TLS and heartbeat.

## U217 implementation record

U217 (2026-12-21, branch `qemu/u217`, staged) lands the G3 QEMU
endpoint under D44 (signed by the user 2026-12-21; `.agents/decisions.md`
D44). No wire or schema change (`link.proto` untouched), no new
dependency, no QEMU core change: the code is the fork-only
`pyqemu-peripheral` shim, the Cython wrapper and `pyqemu`.

**Public spelling (recorded for review; D44 approved the shapes, this
names them):**

- `pyqemu.peripheral` (re-exported by `pyqemu.board`):
  `LinkPort(name, kind, direction, width=0, region=None)` (frozen;
  `kind` `mmio`/`irq`/`gpio`, `direction` `in`/`out`/`inout`, `width`
  the lines of an irq/gpio port and 0 for mmio, `region` an index or
  name into `REGIONS` for an mmio port that serves; `.serves`,
  `.sends`), `Peripheral.IRQ_OUTPUTS` (int, default 0),
  `Peripheral.LINK_PORTS` (tuple of `LinkPort`), `Peripheral.handle`
  (None until bound and again once the device released the binding),
  `Peripheral.link_event(port, line, level, vtime_ns)` (default:
  nothing; since U301/D46 `link_event(port, line, level, vtime_ns,
  applied_ns)`, see the U301 record), `PeripheralHandle` with
  `set_irq(n, level)`, `irq(n)`, `set_level(port, line, level)`, `mmio_read(port, addr, size, done)`,
  `mmio_write(port, addr, size, value, done=None)`, `irq_outputs`,
  `link_ports`, `linked`, `stats` (`queued`, `sent`, `dropped`,
  `failed`), `MAX_IRQ_OUTPUTS` (64), `MAX_LINK_PORTS` (64) and
  `PORT_QUEUE_MAX` (1024), all pyqemu limits.
- One live binding per `Peripheral` instance: `add_peripheral` raises
  `ValueError` before QEMU while the instance's `handle` is set; the
  handle is cleared when the device releases the binding (unrealize in
  `Device.destroy`, `Machine.close`, a failed add), so a destroyed
  instance can be added again.
- On the link a port is `<device name>.<port name>`;
  `Machine.add_peripheral` needs `name=` for a peripheral with link
  ports. `Device.irq_out[n]` of a Python peripheral are its IRQ outputs.
- `pyqemu.link.PeerLink.set_level(port, line, level, vtime_ns=None)`:
  an explicit stamp for a queued event (the default stays the clock).
- U300 (GPIO inputs, D44 follow-up): `Peripheral.GPIO_INPUTS` (int,
  default 0; the device's unnamed qdev inputs, `Device.gpio_in(n)`),
  `Peripheral.gpio_input(line, level)` (callback on each edge, default
  nothing), `PeripheralHandle.input_level(n)` and `.gpio_inputs`,
  `MAX_GPIO_INPUTS` (64, a pyqemu limit). Forwarding to the link is the
  existing `handle.set_level(port, line, level)` inside `gpio_input`;
  no new port kind or descriptor field. Private: `_peripheral_bind(...,
  gpio_inputs=0, gpio_levels=None)`, `_peripheral_gpio_in_level(dev,
  n)`; C: `pyqemu_peripheral_bind(..., nirqs, ngpio_in, errp)`,
  `PyqemuPeripheralOps.gpio_in`, `pyqemu_peripheral_gpio_in_level()`.
- Private extension entries: `_peripheral_bind(..., irqs=0,
  irq_levels=None, unstamped=None, stamp=None, on_release=None)`,
  `_peripheral_irq_level(dev, n)`,
  `_peripheral_link_dispatch(dev, n, addr, size, is_write, value=0)`,
  `_peripheral_link_call(dev, binding, fn, args)`,
  `_without_bql(fn)`; C: `pyqemu_peripheral_bind(..., nirqs, errp)`,
  `pyqemu_peripheral_set_irq()`, `pyqemu_peripheral_irq_level()`.

**Interrupt model (D44 1).** `pyqemu_peripheral_bind()` takes the
output count; realize calls `sysbus_init_irq()` for each after the MMIO
regions (`pyqemu/qemu/pyqemu-peripheral.c:557-562`). A callback sets
pure-Python levels in a list the handle shares with the binding; every
trampoline but realize (read, write, reset, unrealize, link callback)
calls `_PeripheralBinding._commit()` after the body
(`pyqemu/qemu/_qemu.pyx:2764-2821`), which calls
`pyqemu_peripheral_set_irq()` (`pyqemu/qemu/pyqemu-peripheral.c:655`)
for each changed line with the GIL released (a connected input may run
another Python callback) and the BQL held; the shim keeps the committed
level and calls `qemu_set_irq()` only on a change. The reset hold phase
commits what `reset()` set (docs/devel/reset.rst allows driving outputs
there). There is no commit after realize (review round): `build` has
not connected the outputs yet, so what `realize()` set is committed
after the next callback, normally the machine-ready reset. The
callbacks' no-QEMU rule and the U29 guard are unchanged, also for the
handle: `set_level` inside a callback only records the event (it asks
the extension's thread-local callback mark, not QEMU), and `_commit()`
reads `QEMU_CLOCK_VIRTUAL` itself, under the BQL, and passes it to the
handle's `_stamp()`, which queues the recorded events with that time
(the end of the callback). Outside a callback `set_level` stamps with
the link clock (`_virtual_clock_now`/`_VClock.now`, any thread).

**Port service (D44 3).** `pyqemu.board._PortService`
(`pyqemu/board.py:3097`) builds the `Port`s of the peripherals recorded
by `add_peripheral` and is created by `_ChildLink`, whose docstring no
longer calls this "E6 work". A served mmio request and a received
irq/gpio event run on the link reader thread:
`_peripheral_link_dispatch` / `_peripheral_link_call`
(`pyqemu/qemu/_qemu.pyx:3323-3428`; since U301 an event goes through
`_peripheral_link_event`, `:3431-3445`) refuse a caller that holds the
BQL or is in a callback, release the GIL, take the BQL (hand-declared
`nogil` `bql_lock`, `:539`), re-check under it that the device is
still realized and bound (`PYQEMU_PERIPHERAL_READY`) and QEMU not
cleaned up, then dispatch to the region (`pyqemu_peripheral_dispatch`,
the path of a guest access: `valid` checks, the shim's bounds check,
the read/write trampolines) or call `link_event` as a callback, and
release. A retired device answers `ClosedError` (`ERR_CLOSED`), a
failed access `BusError` (`ERR_BUS_ERROR`); an event for it is
dropped. What a peripheral initiates is queued (no I/O in the
callback) and sent by the child's service thread `link-<peer id>-svc`;
a request's `done(value, error)` comes back through
`_peripheral_link_call`. The queue is bounded (review round):
`post()` refuses past `PORT_QUEUE_MAX` operations or once the service
stopped, and the handle counts the operation `dropped`; a guest that
rings faster than the link drains loses operations, not memory. Every
queued operation ends in exactly one of `sent`, `failed`, `dropped`:
`post()` queues under the service lock, as `stop()` queues its stop
mark, so no accepted operation is stranded after the mark, and the
thread writes one terminal count per operation even if the `done`
hand-off raises afterwards (logged, not recounted). All service and
handle counters are written under leaf locks. `_PortService.start()`
attaches the handles before it starts the thread (an early callback's
operations wait in the queue); if the thread cannot start, the handles
are detached and `_ChildLink.start()` runs `finish()` before
re-raising. `_ChildLink.finish()`
(`pyqemu/board.py:3582`) stops the service (handles detached, new work
refused), then ends the session and joins the reader and service
threads inside `_without_bql()`, because a link thread may be waiting
for the BQL in a hand-off; it is exception-safe (session closed, hook
released, then the error raised) and `_child_main` closes the machine
in its own `finally`. All of it runs before `Machine.close()`, which
also drops the machine's link-port records (`Machine._linked`, also
pruned by `Device.close`), so a peripheral is not kept alive after
its device is destroyed or the machine closed. The
link threads are not RCU-registered: no served path reaches
`address_space_*` (an mmio port dispatches to the region; no mem port).

**Test (D44 4).** `tests/pyqemu/test_link_port.py`, meson
`pyqemu-link-port-<target>` (same prerequisites and skip as
`pyqemu-lockstep`): two `Machine.spawn` children
(`tests/pyqemu/link_build.py`: `initiator`, `target`, A32 programs
assembled with llvm-mc and linked with ld.lld) each host a `Bridge`
peripheral; one `Coordinator` in the test process links A `br.irq`
with B `br.irq` and A `br.bus` (mmio out) with B `br.regs` (B's
region). A's guest writes and reads back B's register through the
link (served by B's region dispatch under B's BQL), reads outside B's
region (a bus error back to A's guest), then rings the doorbell: the
link IRQ event raises B's IRQ output into B's CPU IRQ input, B's ISR
acks over MMIO, which lowers the line and answers with a level back;
A withdraws, B withdraws. Results are read over QMP (`xp` of RAM and
of the peripherals' registers); both children exit 0 without sanitizer
reports. A second case (`link_build:writer`) closes the coordinator
while A's guest writes B's register in a loop: writes arrive while the
link is up, fail (RERR) after the DOWN, and the machine keeps running
and quits cleanly. `test_queue_stamps_and_lifetime` (one local
machine) checks that `set_level` in a callback reads no clock and gets
the trampoline's virtual-time stamp, the queue bound and its drop
counts (also a post racing the stop), the realize level committed
only after the machine-ready reset, the one-live-binding rule (a
refused second add leaves the first binding working) and, with
weakrefs, that no peripheral outlives destroy or close. Pure-Python
cases check `LinkPort` and the handle; `test_link.py`
`test_level_vtime` the `vtime_ns` checks of `PeerLink.set_level`. Local
machine cases in `tests/pyqemu/test_peripheral.py`:
`test_irq_output_commit` (commit on the main thread, in the reset hold,
on the vCPU with the guest's ISR; the guard inside the callback),
`test_irq_output_and_link_port_checks` (checks before QEMU, destroy and
rebind), `test_link_hand_off` (the hand-off from a thread without
locks on a live and a retired device, a raising link callback,
`_without_bql()` joining a thread that waits for the BQL).

**Not done (D44 follow-ups and limits):** Python peripheral GPIO
inputs were added by `qemu:U300` (record below); the application time
of a received event was settled by `qemu:D46` and added by `qemu:U301`
(record below: applied on receipt, lateness at the application instant
under the BQL, `applied_ns` passed to `link_event`);
re-sending line levels on DOWN, RESET or attach (`qemu:U302`; a line
raised before the sink attached, or left high at a DOWN, stays as it
was); `mem` and stream ports. The machine IR lowering
(`pyqemu/construct.py`, U24) refused `irq_out` on a `python` node as
U230 option B did when U217 landed; `qemu:D45` (U303) opened it: a
declared `irq_out` line (an int below the class's `IRQ_OUTPUTS`) lowers
to `Device.irq_out[n].connect`, the D6 wire unchanged. Per-edge cost:
each link event or served access takes the BQL and gives up and retakes
the GIL on the link thread, a Python thread with its own thread state (not
measured). The ports are bound at the handshake: a
peripheral added later has none.

## U300 record (GPIO inputs: a C device's output to the link)

U300 (2026-12-22, branch `qemu/u300`, staged) adds GPIO inputs to the
Python peripheral under D44; the public spelling is in the U217 record
above and the mechanics in python-peripheral-api.md (U300 notes). No
wire or schema change (`link.proto` untouched), no new dependency, no
QEMU core change, and the callback rules are unchanged: a C device's
`qemu_set_irq()` reaches the shim's qdev input handler, which calls
`gpio_input(line, level)` on an edge as a peripheral callback (BQL,
then GIL; thread marked; no QEMU call; exceptions recorded). A level
event the callback queues with `handle.set_level` is stamped by the
trampoline's commit, which runs inside the driver's `qemu_set_irq()`
right after the callback, so the `vtime_ns` on the wire is the virtual
time of the edge (section 6), and it is queued without blocking for
the child's service thread. This is the "QEMU IRQ outputs to third
parties" path without G1: a C output reaches the link only through a
Python peripheral that forwards it; G1 stays deferred (D21, D44).
Teardown: `Device.destroy` refuses a peripheral whose input a
connected output still references; after the retirement at
`Machine.close` an edge reaches no Python, so no event is queued.
Tests: `tests/pyqemu/test_link_port.py` `test_c_gpio_output_to_link`
(child A: guest -> PL061 -> `Tap.gpio_input` -> `tap.lines`; child B:
`Sink.link_event` sees the four edges in order with non-zero,
non-decreasing stamps) and `tests/pyqemu/test_peripheral.py`
`test_gpio_input_from_c_device` (exact stamp on a stopped machine,
vCPU edges, re-entry, guard, teardown). Not done: named input lists,
machine-IR `irq_in` on `python` nodes (D45 deferred it until U300; not
part of U300's verify: follow-up `qemu:U310`), a bound on the
recursion of an inverting GPIO input self-loop (`qemu:U309`), U302.
(U301 landed later; record below.) Review round: the IRQ commit is
re-entrant (a GPIO edge driven by a commit can run a callback that changes the line being committed);
`_PeripheralBinding._commit()` records the level it hands to the shim
before the call, so a nested commit is never overwritten
(`test_gpio_input_nested_commit`: self-wired and A->B->A loops).

## U250 record (lockstep on the G3 endpoint)

U250 (2026-12-21, branch `qemu/u250`, staged) moves the lockstep T2/T3
scenarios onto spawned children with `LINK_PORTS`
([`virtual-clock-hook`](virtual-clock-hook.md) section 13.5). No wire or
schema change. It found that a level event queued by a peripheral could
leave after the WAITING of the quantum it was stamped in: the service
thread and the time thread are independent, so the receiver saw it a
quantum late. `PeerLink` now takes `before_waiting=` (called on the time
thread after it saw a park, before that park's WAITING), and a pyqemu
child passes its port service's `flush` (`pyqemu/board.py`
`_PortService.flush`). The `before_waiting=` spelling was confirmed by
the user 2026-12-22 (U305; kept, no rename).

What section 6 ordering holds for the G3 endpoint since U250: every
*level event* a peripheral queued before a park is on the wire before
that park's WAITING. Not ordered: a *request* frame (handed off when
the service thread takes it, before it is written, because its
response comes through the reader thread) and request completions; the
CLAIM's first WAITING (sent by the reader thread without a flush).

## U301 record (link-event application time, D46)

U301 (2026-12-22, branch `qemu/u301`, staged) implements `qemu:D46`
(signed by the user 2026-12-22; `.agents/decisions.md` D46). No wire or
schema change, no new dependency, no QEMU core change: the extension,
`pyqemu.board._PortService`, `pyqemu.link.peer` and `pyqemu.peripheral`.

**Rule.** A received irq/gpio event is applied on receipt, in lockstep
and in advisory mode: the link reader thread hands it to the
peripheral under the BQL at once (U217). Its lateness is `applied_ns -
vtime_ns`, where `applied_ns` is the receiver's virtual time at the
application instant. A positive value is late: it is counted in
`events_late`, and the cumulative maximum is kept in
`max_lateness_ns`. Zero or negative (a future stamp, applied early) is
not counted, and nothing reports early events or how early they were.
In advisory mode a stamp of 0 (an unclocked sender) is still counted as
an event but never timed (U46). Holding an event back until its stamp
(D46 options B/C) was not taken.

**Public spelling (D46 approved the change):**

- `Peripheral.link_event(port, line, level, vtime_ns, applied_ns)`:
  `applied_ns` is this machine's `QEMU_CLOCK_VIRTUAL`, read by the
  extension under the BQL just before the callback. The callback still
  makes no QEMU call; the U26 rules are unchanged. A four-argument
  override gets a `TypeError`, which is recorded as a raised link
  callback; such an event (status `raised`), like one for a retired
  device (`closed`), has no application time and is timed at receipt
  (`_PortService._eventer` returns a time only for status `ok`).
- `pyqemu.link.Port(event=...)`: an event handler may return the
  virtual time (int ns) at which it applied the event, and `PeerLink`
  times the event against it. If the handler returns anything else,
  the event is timed against the session clock read at receipt (the
  hook's `now()` for a lockstep peer), as before. This keeps
  non-pyqemu peers working. Documented on `Port` and in the
  `pyqemu.link` package docstring.
- Private: `_peripheral_link_event(dev, binding, fn, args)` returns
  `(status, applied_ns)`. It is the U217 hand-off: refused under the
  BQL or inside a callback, with the device re-checked under the BQL.
  It reads the clock under the BQL and calls `fn(*args, applied_ns)`;
  `applied_ns` is None when status is `closed` and fn was not called.
  `_peripheral_link_call()` remains the hand-off for completions. The
  internal methods are now `_TimeAdapter.event(vtime_ns, applied_ns)`
  and `PeerLink._advisory_event(vtime_ns, applied_ns)`.

**Lateness at application time.** Before U301, `PeerLink._serve`
counted an event on the reader thread before the hand-off, using
`vclock.now()` or the session clock. While the receiver was running,
that was only a lower bound: the clock moves while the reader waits
for the BQL, and under icount the vCPU runs without the BQL. Now
`_serve` calls the handler first and counts with the time the pyqemu
port service returns (`_PortService._eventer`), which is the
`applied_ns` the peripheral saw. The CLOCK that reports the counters
is sent as before: ahead of the next WAITING in lockstep, and with each
heartbeat PING in advisory mode.

**Q8 (a) for received events.** The reader thread finishes serving a
frame before it reads the next one. An event that reaches a WAITING
peer before its GRANT is therefore applied, with its IRQ commit done,
before the grant is posted. It is applied at `wait_vtime`, and a device
timer armed there fires on the next resume, after every port request
and event served at that instant (virtual-clock-hook.md section 8 Q8,
13.3). U250 makes a level event leave before the WAITING of the
quantum it was stamped in. Together, an event stamped in quantum k is
applied before the receiver's GRANT k+1, so it is at most one quantum
plus one instruction late.

**Tests (real spawned source and sink, no stub peer, no probe):**

- `tests/pyqemu/test_lockstep.py` `test_u301_late_events_reported`.
  Setup: quantum 10 ms. `lockstep_build:late_src` (GPIO guest,
  `LimitedSrc`, 200 toggles in the first 1.6 ms) sends to `hold_sink`.
  That is a busy counting loop; its link threads read a virtual clock
  that moves only when an icount slice ends, so it lags while b runs.
  b's `HoldSink` records each stamp and `applied_ns`. On the first
  event it queues an MMIO read on an unlinked `hold` port, whose
  failure completion holds b's BQL for 0.3 s on the service thread
  (test-only). The event the reader receives meanwhile is applied only
  after b's vCPU reached its boundary, much later than the lagging
  receipt clock. Checks:
  - the stamps are exact;
  - the applied times are in order, inside b's first quantum (or at its
    boundary, up to 8 ns over), within one quantum of each stamp;
  - the late count and maximum computed from the records equal b's
    reported `events_late`/`max_lateness_ns`;
  - the last events were applied at the boundary, so at least one is
    late.
  Measured: 200 of 200 late, max 9,983,616 ns. Fail-before, in a
  `/tmp` copy with the pre-U301 `pyqemu/link/peer.py` (counting at
  receipt): 3 of 3 runs fail. b reports `max_lateness_ns` 9,975,424
  (or 9,959,040) against 9,983,616 (9,967,232) from the application
  times. With the pre-U301 `board.py`/`peripheral.py` as well (the
  four-argument call), both U301 lockstep tests fail: the five-argument
  fixtures raise and record nothing.
- `test_u301_event_while_waiting` (T3 with an event instead of an MMIO
  read). Both peers are WAITING at q. An HMP `xp` of `poke_src`'s POKE
  register makes a's `PokeSrc` toggle its line, stamped at a's
  `wait_vtime`. Checks:
  - b's `EventTimer` gets `applied_ns == wait_vtime(b)` for both edges
    and raises its IRQ output into the nRF51 RNG's `tep_start`;
  - while b is WAITING, VALRDY stays clear, no ISR runs, and the
    registers and WAITING count do not change;
  - after the next GRANT the ISR interrupts b's loop at the WAITING PC
    and r0, and reads CNTVCT at `wait_vtime + 16`;
  - both peers stand at the same instant, so the events are on time
    (`applied_ns` equals the stamp) and b reports no late event.
- `tests/pyqemu/test_link_port.py` `test_event_applied_time_advisory`
  (performance mode, the U300 children, 200 ms heartbeat): b's `Sink`
  records `applied_ns` (non-zero and non-decreasing), and its heartbeat
  CLOCK reports exactly the late count and maximum lateness those times
  give. Fail-before: with the pre-U301 `pyqemu/link/peer.py`, which
  counts at receipt, 3 of 3 runs time out waiting for the CLOCK to
  match. The host-paced clock advances during the BQL hand-off.
- `tests/pyqemu/test_peripheral.py` `test_link_hand_off`: the hand-off
  appends the time and returns it; a raising callback gives `('raised',
  <time>)` and is recorded; a retired device gives `('closed', None)`.

**Limits.** Early events do not show in the link counters; only the
peripheral sees them, as a negative `applied_ns - vtime_ns`. In
advisory mode the peers' clocks are independent, so lateness also
includes their offset (synchronization-design.md 14.3). An event for a
retired device is not applied and is timed at receipt.

## U358 record (D71: event-mirrored default, synchronous proxy)

U358 (2026-12-24, branch `qemu/u358`, staged) implements D71 on the
G3 endpoint; the wire is unchanged (a sync proxy is an ordinary `out`
mmio port; `link.proto` untouched).

- **Default, event-mirrored.** Doorbell/IPCC/EXTI-style state lives in
  each instance and is mirrored by level events (U217/U300/U301) and
  asynchronous requests; no guest access waits for the link. Test:
  `pyqemu-link-doorbell-<target>` (four-phase tx/clr handshake per
  channel between two spawned children).
- **Synchronous blocking proxy** for explicitly marked devices
  (`LinkPort(..., 'mmio', 'out', region=, sync=True, deadline_ms=)`):
  the region's accesses go to the device's C sync slot
  (`pyqemu-peripheral.h`, "synchronous blocking proxy"). The accessor
  checks `may_block` (no GIL, not in a callback, not a coroutine or
  iothread), releases the BQL, posts and waits on a `QemuCond`; the
  child's `link-<id>-sync-<n>` thread (`_PortService._sync_run`) takes
  the request without BQL and GIL, calls `PeerLink.mmio_read/write`
  with the port's deadline (relayed on receipt by the coordinator, not
  held to a barrier), and completes it with MEMTX_OK or, for any
  `LinkError`, MEMTX_ERROR.
- **Lock order.** BQL, GIL, then a leaf (the slot mutex, the
  service/endpoint locks). The accessor holds none while waiting; the
  sync thread never takes the BQL; the owner's reader thread takes only
  the owner's BQL to serve. Two proxies pointing at each other cannot
  deadlock (each vCPU waits BQL-free; each reader serves).
- **Lockstep.** The waiting vCPU cannot reach its park, so a pending
  `pause_all_vcpus()` waits for the round trip, which completes in real
  time because the owner serves on its reader thread whether RUNNING or
  WAITING; the guest's virtual time does not advance during the wait.
  Tested by the handover under `SyncPolicy(quantum_ns=100_000)`.
- **Teardown.** `_PortService.stop()` (and the device's retirement:
  unrealize, close_all, finalize) closes the slot: waiters wake with
  MEMTX_ERROR, the sync thread's take returns None, a late completion
  is counted stale. The thread holds its own QOM reference
  (`object_ref`), dropped by `release()` after the join with the BQL.
- **One owner.** The owner hosts the model on an `in` port; a region is
  either served/local or proxied, by one sync port (`_link_ports`).
- **Epochs (review round).** `sync_open()` returns a new epoch and is
  refused while a server is attached or an accessor of the previous
  epoch still owns the slot; `sync_take(epoch)` ends for a stale epoch;
  `sync_complete()` is refused once the slot is closed (even before the
  woken accessor freed it) or for another epoch, counted stale. A sync
  thread whose take or completion raises closes its slot first.
- **Caveats.** No C-side timeout (the deadline is the link's: the
  port's `deadline_ms` up to 60000 ms, else `DEFAULT_DEADLINE_MS` =
  5000); RCU grace periods wait up to that deadline; the access
  releases the BQL, so a main-loop/DMA/timer caller reaching a proxy
  region loses BQL continuity and the main loop blocks for the wait
  (mpqemu precedent, intentional). Retirement while an access waits is
  untested (same wake path as close).

## U39 implementation record (first foreign-simulator bridge)

U39 (2026-12-22, branch `qemu/u39`, staged) implements the first
layer-3 adapter for a foreign simulator, on the stub-simulator path:
no simavr, Verilator or Icarus is installed on the host and none is
added. No wire or schema change (`link.proto` untouched), no new
dependency, no QEMU C change, no machine-model or coordinator change.

**User decision (2026-12-22, after the U39 dual review):** the bridge
is built on `PeerLink(kind='foreign')`, not as a standalone wire-session
implementation (the first U39 draft re-implemented handshake, `seq`,
heartbeat, WELCOME checks, ERROR mapping and BYE/DOWN; the review found
it duplicated and weaker than `PeerLink`). Basis: section 1 makes the
`Link` API optional for a foreign emulator that runs in process with
Python; the user chose it for this in-process Python adapter. A
simulator outside Python (Verilator with a C shim, say) still
implements the wire contract itself; that path stays possible later,
and which real simulator comes first, with what dependency, is still
open.

**Shape.** `pyqemu.link.bridge.SimBridge` owns one `PeerLink` (`.link`)
with `kind='foreign'` (HELLO `PEER_FOREIGN`), the capabilities
`BRIDGE_CAPS` (`port.mmio`, `port.mem`, `port.gpio`, `port.irq`, v1;
no `port.stream`, no `time.lockstep`) and one `Port` per `SimPort`,
whose handlers call the `Simulator`. Everything on the session is
`PeerLink`'s: handshake, WELCOME checks, `seq`, heartbeat with the
advisory CLOCK, ERROR mapping (a `RemoteError` keeps its code, a code
outside v1 its number, a `LinkDown` from the simulator is `ERR_CLOSED`,
anything else `ERR_INTERNAL`), BYE, DOWN, `TlsError` from `start`. The
bridge adds three rules:

- every simulator call (a served request or event on the reader thread,
  `drive(fn, *args)` from any other thread) runs under one simulator
  lock, and the edges it `emit`s are sent with `PeerLink.set_level`
  (stamped with `now()` at the emit) before that lock is released: edges
  leave in simulator order whatever thread ran the call, and a served
  write's edges leave before its response (`PeerLink` sends that after
  the handler returns);
- `PeerLink`'s `clock` is the simulator time cached after each call; it
  never takes the simulator lock, so PINGs, PONGs and CLOCKs are not
  held back by a long simulator call. A response is stamped with the
  cached time when the request was served (`PeerLink` builds it before
  the handler runs); an edge with the time it was emitted;
- a received line event is applied on receipt; the handler returns the
  cached time after `line_in`, against which `PeerLink` times it (D46);
- after each call the bridge re-reads `now()` and then sends the edges.
  If `now()` raises, the error is logged, the cached time stays as it
  was, the edges are still sent, and the call's own exception is the
  one raised.

What the heartbeat test proves: during a 0.6 s `drive()` (four 150 ms
windows at the coordinator, the bridge and the cpu) the bridge's pinger
keeps sending PINGs, so the coordinator sees traffic and does not take
it DOWN; a request relayed meanwhile waits for the simulator lock on
the bridge's reader thread, where `PeerLink` does not count the time in
the handler as silence, and is answered after the call. It does not
prove liveness if the bridge's own threads cannot run (a simulator
that holds the GIL, a blocked transport): the coordinator's idle check
then still takes the bridge DOWN, as for any peer.

**Surface (provisional spelling, recorded for review; not re-exported
from `pyqemu.link`):** `SimPort(name, kind, direction, width=0)` (kind
`mmio`/`mem` with direction `in` and width 0 only, `gpio`/`irq`
`in`/`out`/`inout` with an int width 1 .. 2**32-1; `check()` raises
`ValueError`); `Simulator` with `bind(emit)`, `now()`, `mmio_read`,
`mmio_write`, `mem_read`, `mem_write`, `line_in` (port name first);
`SimBridge(transport, peer_id, sim, ports, *, auth=('none', b''),
pb=None, heartbeat_ms=1000, heartbeat_misses=3)` with `start`,
`drive`, `notify_reset`, `bye` (an unstarted bridge only closes: no
BYE before HELLO), `close`, `wait_down`, `link`, `bound`, `caps`,
`is_down`, `down_reason` and `stats` (edges `emitted`, `unbound`,
`unsent`); `BRIDGE_CAPS`.

**Stub simulator** (`tests/pyqemu/test_link_bridge.py` `StubSim`):
32-bit registers (ID, CTRL, STATUS W1C, DOORBELL, GPIO_OUT, GPIO_IN,
SCRATCH, GPIO_TOGGLE, and registers that raise `RuntimeError`,
`LinkDown` and a code-77 `RemoteError`), 4 KiB RAM, one IRQ output,
four GPIO inputs and outputs, `toggle` and `stall` for `drive`; virtual
time starts at 1000 ns and moves 10 ns per served access (1 ns per
`toggle`), so every stamp is deterministic.

**Test:** `tests/pyqemu/test_link_bridge.py`, meson `pyqemu-link-bridge`
(suite `pyqemu`, same prerequisites and 77 skip as `pyqemu-link`), 22
cases. The tap logs a sent frame before it writes it (the bridge's
sends are serialized, so the log keeps their order), so a test that
looks at the log once the other end has answered always finds the
frame. With the frame logged after the write, as in the first draft of
the tap, the reviewer saw `test_demo_exchange` fail 6 of 40 runs under
parallel load (a missing last `tx ERROR`, or `rx WELCOME` before `tx
HELLO`), and 1 of 40 runs failed here. With the fix, 40 of 40 pass
(5 rounds, each running 8 copies of
`test_link_bridge.py --gendir <build>` at once with the build venv's
Python).

- Demo (`test_demo_exchange`): a real `Coordinator`, the bridge
  attached over a socketpair through a tap, a `PeerLink` `cpu` driving
  it — ID/scratch read and write, a 64-byte memory write and read, CTRL
  then DOORBELL (the IRQ is at the cpu before the write returns), STATUS
  W1C (IRQ lowered), a GPIO input edge (IRQ raised; the bridge's next
  CLOCK reports it late, 1 event, 580 ns), GPIO_OUT (two edges), three
  bus errors and an `ERR_INTERNAL`. The tap parses the bridge's frames
  with its own framing code; the test compares the exact recorded
  exchange (40 frames without the heartbeat; printed to stderr, so the
  meson test log holds it) and checks `seq` 1..n in each direction.
- `test_concurrent_edge_order`: 300 `drive(toggle)` edges on line 0
  from a thread while the cpu makes 100 served GPIO_TOGGLE writes on
  line 1. The edges on the wire equal the simulator's emission list
  (order and stamps), the cpu receives the same list, each line
  alternates from high and ends at the register's level, and the k-th
  line-1 edge lies between the k-th write request and its response.
- `LongSimulatorCall.test_long_drive` (above).
- Others: heartbeat PING/CLOCK seen by the coordinator; `drive`
  emitting after `advance` and refusing bad lines; BYE from the bridge
  (coordinator `on_down`, the cpu's next request `ERR_CLOSED`);
  coordinator close (bridge DOWN `bye received`, a later edge counted
  `unsent`); RESET notice (coordinator `on_reset`); error mapping
  through the coordinator (`ERR_CLOSED`, `ERR_77`); a duplicate peer id
  (REFUSE `ERR_BUSY`); against a raw coordinator `ERR_UNKNOWN_PORT`,
  `ERR_MALFORMED`, `ERR_UNSUPPORTED`, dropped events, duplicate `seq`,
  PING in order, `seq` gap, framing fault (no ERROR), REFUSE, WELCOME
  version, capability and binding checks, heartbeat DOWN, `bye()` on an
  unstarted bridge (no frame at all); `SimPort` checks; the import check
  (relative imports `peer` and `errors` only, nothing of the
  coordinator); the bridge and stub in a child process over a passed
  socketpair fd; `test_now_fails_after_call` (a `now()` that raises
  after a call neither replaces the call's exception nor keeps its edge
  back, and the cached time stays).

Fail-before (each in a /tmp copy of the tree, 3 of 3 runs):

- `_clock` reading the simulator under its lock (the first draft's
  behaviour): `test_long_drive` fails, the coordinator takes the bridge
  DOWN during the stall (the cpu gets `ERR_CLOSED: peer sim went
  down`);
- the edges sent after the simulator lock is released (the first
  draft's shape): `test_concurrent_edge_order` fails, the wire edge
  list differs from the simulator's emission order.

**Not done:** a real simulator backend (simavr, Verilator via a C
shim, Icarus/VPI) — none installed, and any of them is a new
dependency for the user to approve; the bridge as an initiator
(mmio/mem requests from the simulator, e.g. a DMA master); stream
ports; `time.lockstep` (a lockstep simulator needs a grant-driven
stepping contract, or `PeerLink(vclock=...)`); a pipe or stdio
transport for a filter-process simulator (deferred, U38); the U40
conformance suite.

## U40 record (fault injection)

U40 (2026-12-22, branch `qemu/u40`, staged) adds a fault-injecting
transport and the fault-case tests. No wire or schema change
(`link.proto` untouched), no change to the endpoint, peer or
coordinator, no new dependency, no QEMU change.

**Wrapper** (`pyqemu/link/faults.py`; provisional spelling, not
re-exported from `pyqemu.link`, like the U39 bridge):
`FaultTransport(inner, faults, pb=None, private=None)` wraps any
`Transport` and applies `Fault(action, direction='tx', match=None,
skip=0, count=1, delay=0.0, edit=None)` rules to whole frames. Actions
`drop`, `duplicate`, `reorder` (held until the next frame in that
direction), `delay`, `disconnect` (closes the inner transport instead of
passing the frame), `tamper` (decode, `edit(env)`, re-encode, same
payload). `tx` cuts frames out of what `send` gets; `rx` reads one
frame at a time. `match` is a MsgType name or a predicate on the
`Envelope`; the first rule that acts decides. It never renumbers `seq`,
passes broken framing through untouched, and keeps what one `send`
carried in one inner write unless a delay or disconnect splits it (the
first version wrote frame by frame; then a REFUSE after HELLO was lost
to the failed PORTS write in 2 of 40 parallel runs, the U38 handshake
rule). A frame whose header does not decode is never tampered with
(it passes untouched and does not count). A frame a reorder or a delay
still holds when the stream ends or the transport closes is lost and
logged `held_lost` (a `close()` cuts a delay short). `private=`
overrides the inner transport's privacy. `log` and `acted` record what
it did; a `Fault`'s `seen`/`acted` are run-time counters, not
constructor arguments, so a rule belongs to one transport.

**Observed behaviour** (`tests/pyqemu/test_link_fault.py`, meson
`pyqemu-link-fault`, 32 cases: 28 link cases summarized below and 4
wrapper self-tests (rule checks, frame splitting with skip/count, an
undecodable header under `tamper`, an rx delay cut short by `close`);
heartbeat off unless stated; the log ends with one PASS/FAIL row per
case, 32 rows):

| Fault | Observed |
|---|---|
| drop request (peer -> coordinator) | requester `LinkTimeout`, target not called; the next frame: coordinator DOWN `seq gap: 4 after 2`, the next request `LinkDown` |
| drop response | target served once, requester `LinkTimeout`; the next frame: requester DOWN `seq gap: 3 after 1` |
| drop event | nothing notices until the next frame; then coordinator DOWN, neither event delivered |
| drop the last event, heartbeat 50 ms | the next PING shows the gap, DOWN after about 50 ms |
| duplicate request / response / event / HELLO | copy discarded by `seq` and counted (`duplicate` 1); target served once; event delivered once; link up |
| reorder peer -> coordinator | coordinator DOWN at the early frame, no event delivered |
| reorder coordinator -> peer | that peer DOWN; the coordinator detaches it (`on_down`); the other peer gets `ERR_CLOSED` and stays up |
| slow response 0.2 s, deadline 2 s | answered after 0.2 s |
| slow response 0.5 s, deadline 0.1 s | requester `LinkTimeout`; the late answer is dropped at the relay (`late` 1); link up |
| peer's send stalled 1.5 s, coordinator heartbeat 100 ms x 3 | coordinator DOWN (`heartbeat`) after 0.3 s (the stalled sender's pinger cannot send); relayed request `ERR_CLOSED` at 0.3 s |
| peer's reader stalled 0.8 s, same heartbeat | session stays up: its pinger still sends, so the heartbeat proves the sender alive, not the reader; the request times out by its deadline and the late answer is dropped |
| target disconnects while answering | requester `ClosedError` (`peer dev went down`); target DOWN; reconnect is a new session (`seq` from 1) and serves |
| requester's transport ends mid-request | its outstanding request fails `LinkDown` at once, not at the deadline |
| disconnect at HELLO | `start()` raises `LinkDown`; no session, no `on_down` |
| token altered in flight | REFUSE `ERR_AUTH` `token rejected`; the real token was not seen, stays valid and is accepted afterwards |
| `none` on a transport marked shared | REFUSE `ERR_AUTH`; a token is accepted |
| unknown auth scheme; major altered to 2 | REFUSE `ERR_AUTH`; REFUSE `ERR_VERSION` |
| HELLO peer id altered over TLS | REFUSE `ERR_AUTH` `client certificate names 'cpu', not 'dev'` |
| unknown Envelope field (number 100) on every frame, unknown capability `x.future`/9 | the field reaches the coordinator in every frame (checked on the decoded headers) and is ignored; capability left out of the intersection; traffic served |
| unknown message type 99 | request: `ERR_UNSUPPORTED`; event: dropped and counted; link up |
| duplicate + delay + drop over loopback, socketpair, owner-only Unix socket, TCP/mutual TLS | the same on each: duplicate discarded, delayed read answered, the drop takes the coordinator session DOWN |

All match section 10 and the U37/U38 records; no divergence was found.
The TLS cases need `openssl` (skipped without it, as in
`test_link_net.py`); the test skips (77) as `pyqemu-link` does.

Stability: 80 of 80 runs pass (10 rounds of 8 copies at once with the
build venv's Python), both for the 30-case version and again for the
32-case version after the review round. Fail-before: with the endpoint's `seq` checks removed (a /tmp
copy, one run, 30-case version), 14 of the 30 cases fail (every drop,
duplicate, reorder and transport-matrix case); with the pre-review
wrapper, the two review-round wrapper tests fail (tamper called `edit`
with no envelope; a closed rx delay still delivered its frame).

**Not done:** section 12's conformance suite in its foreign-peer form
(a minimal reference peer and a suite a foreign implementation runs
against it): how the suite reaches a peer outside Python (a spawned
process over socketpair/Unix socket, a script of frames) is a design
choice for the user. Not added here because already covered elsewhere:
framing limits, every request/response pair and the ERROR codes,
deadlines and heartbeat loss (`test_link.py`, `test_link_net.py`),
lockstep grant accounting (`test_lockstep.py`, needs QEMU). Faults are
not injected into the lockstep time messages or a spawned QEMU child.

## U326 record (Ethernet segment, D47 stage 1)

U326 (2026-12-22, branch `qemu/u326`, staged) adds the vSwitch core
(`pyqemu/link/switch.py`) and the coordinator medium `EthSegment`
(`Coordinator.add_segment`); the full record is
`pyqemu-vswitch.md` section 10. U330 (D50) exports the spelling from
`pyqemu.link`. Effects on this contract:

- No wire or schema change; `PeerLink` unchanged. A segment port is an
  `eth` port bound at PORTS (any direction; an output-only port only
  sends, an input-only one only receives); its STREAM_DATA goes to the
  segment, which sends one copy per egress port.
- Without a policy or in performance mode a copy keeps the originator's
  `vtime_ns` (section 7's relay rule for events).
- Section 10 backpressure applies per copy: a copy for a target over
  `max_queue_bytes` (or not up) is dropped and counted (target
  `backpressure`, segment port `dropped`/`dropped_flood`); never an
  ERROR, the source stays up. In lockstep each port may hold only its
  fair share of the segment buffer (`dropped_buffer` past it).
- Lockstep (section 6; D47 clarification, user-confirmed 2026-12-22):
  the segment holds a quantum's frames and forwards them at the
  barrier, before the next round's GRANTs are queued, ordered by the
  stamp on the master timeline (`vtime_ns` minus the participant's
  base; the last barrier's master time for a peer that is not a
  participant), then the segment attach index. This is the one place
  where a relayed event's `vtime_ns` is not forwarded as is: a copy for
  a claimed participant carries `receiver base + stamp`. Implementer
  choices (U326, not user-confirmed): the stamp is clamped to the
  granted quantum, and a copy for a peer that is not a participant
  carries the master-timeline stamp. A frame stamped in quantum k is therefore
  applied before GRANT k+1, at most one quantum late, whatever the
  peers' bases (tested with equal bases and with a receiver base 88 µs
  above the sender's; no run failure). `run_until` returns once the
  last barrier's copies are sent; at a failed or closed run the held
  frames, and any frame received after it, are dropped and counted
  (`discarded`).
- A segment port's MAC entries are flushed at DOWN, at a new session
  of the peer (reconnect) and at a RESET notice (section 10).

## U328 record (vSwitch host uplink, D47)

U328 (2026-12-31, branch `qemu/u328`, staged) adds the optional
host-network uplink of an `EthSegment`; the full record is
`pyqemu-vswitch.md` section 15. Effects on this contract:

- No wire or schema change, no `PeerLink` change. The uplink is a
  segment port with no session: its far side is a QEMU child
  (`-M none`, a `tap`/`bridge`/`vmnet-*` netdev, `user` only with
  `slirp=True`) joined by a hub to `-netdev stream` over an inherited
  socketpair, so the coordinator speaks QEMU's `stream` framing
  (u32 big-endian length + frame, `net/stream_data.c`), not D6.
- A frame from the host has no originator stamp: on receipt it gets a
  new STREAM_DATA stamped with the coordinator's clock; under lockstep
  it is held like a non-participant's frame (the master time of the
  last barrier) and forwarded at the barrier. A run with an uplink is
  not repeatable (`EthSegment.status()['repeatable']`).
- Section 10 backpressure: a copy for the host is queued to the
  child's writer (bounded, `max_queue_frames`); full or not up, it is
  dropped and counted (segment port `dropped`/`dropped_flood`; uplink
  `tx_dropped`/`tx_down`). Never an ERROR.
- Section 11: the switch and the coordinator need no privilege; the
  host exposure and privilege are the child's backend's
  (`docs/system/security.rst` least privilege and fd passing). No
  vulnerability is classified here.
- Adapter shape and names approved by D93 (`qemu:D93`, 2026-12-31).
  A frame toward the host is capped at QEMU's `NET_BUFSIZE` (69632;
  the child's `stream` netdev closes on a longer one). The D93 names
  stay out of `pyqemu.link.__all__`; the export is deferred by the
  user (2026-12-31) and documented in `pyqemu/link/__init__.py`.

## U329 record (E3 eth netdev, D49 and D51-D56)

U329 (2026-12-23, landed `6dff42eda5`) adds the first C peer of
this contract: the QEMU netdev `x-pyqemu-link` (`net/pyqemu-link.c`),
compiled only with `--enable-pyqemu-link` (`CONFIG_PYQEMU_LINK`,
meson option `pyqemu_link`, default off; D56). Full record:
`pyqemu-vswitch.md` section 13. Effects on this contract:

- No wire or schema change; `link.proto` and the Python endpoint are
  untouched. The C codec is generated at build time by
  `scripts/pyqemu-link-codegen.py` (an in-tree parser of the proto3
  subset `link.proto` uses; no protoc, no protobuf runtime in C; D52)
  over hand-written wire primitives `net/pyqemu-link-pb.{c,h}`. It
  follows proto3 parsing (unknown fields of wire types 0/1/2/5 skipped,
  a known field of another wire type skipped, last scalar and oneof
  member win, submessages and repeated fields merge, strings UTF-8
  checked, varints over 10 bytes, field 0, lengths past the buffer and
  wire types 6/7 refused) with one deliberate difference: groups (wire
  types 3/4), which protobuf skips, are refused (the contract has none).
- The netdev is a `PEER_QEMU` peer with one inout `PORT_ETH` port and
  offers only `port.stream` (never `time.lockstep`, D55). It mirrors
  `PeerLink`'s session rules: HELLO and PORTS in one write, PING
  answered before WELCOME too, WELCOME checks (major, minor, offered
  caps, a binding only for its own port), seq duplicates discarded and
  gaps DOWN, ERROR (`ERR_UNSUPPORTED`, `ERR_UNKNOWN_PORT`,
  `ERR_MALFORMED`) only for requests, events dropped and counted,
  time messages dropped, a framing fault closing the transport, the
  heartbeat (PING plus the advisory CLOCK in one write every
  `heartbeat-ms`, DOWN after 3 silent intervals) and a 5 s handshake
  timeout. A new chardev OPENED is a new session from seq 1.
- Time (D53): TX stamps `QEMU_CLOCK_VIRTUAL` read under the BQL; RX
  applies on receipt at `qemu_send_packet_async` and times the
  lateness there (stamp 0 not timed; a future stamp not late, D46).
  In lockstep the coordinator admits it but never claims it, so its
  frames follow D47's non-participant rule (the last barrier's master
  time); P2 `EthSegment` stays the lockstep placement.
- Section 10 backpressure on the C side: a bounded send buffer (guest
  frames dropped past 1 MiB, a 64 KiB reserve for protocol frames,
  DOWN past it) and at most 64 received frames queued in QEMU's net
  layer (the rest dropped, `events_dropped`); the chardev is always
  read so PINGs are answered. Seq numbers are assigned only to frames
  actually queued, so drops never create a gap.
- Section 11: a build with E3 is not TCG-only (the netdev can be used
  with KVM machines); it is default off and no vulnerability is
  classified here.
- A session the netdev ends asks the chardev to disconnect: a socket
  chardev closes (and with `reconnect-ms` starts the next session); an
  fd or pipe chardev has no disconnect and stays open, its input
  discarded until it closes.
- Tested: stock `qemu-system-arm -M none` only (`pyqemu-link-netdev-arm`,
  `test-pyqemu-link-codec`); not tested: `auth=tls`, pyqemu children,
  a guest NIC. U494 (2026-12-31) added both: a spawned pyqemu child
  whose guest drives an `stm32mp1-eth` on the netdev, on an
  `EthSegment` with a stub peer and with a U328 uplink
  (`pyqemu-link-netdev-child-*`; `pyqemu-vswitch.md` section 16). In a
  child the chardev is a server made by `Machine.add_chardev` and the
  coordinator side connects to it; `auth=token`/`tls` are not reachable
  from a child yet (new-API follow-ups, deferred by the user,
  `qemu:U501`). The child test is registered for `arm-softmmu` and
  `aarch64-softmmu` (U501).

## U334 record (partner lifecycle notice, D57)

U334 (2026-12-23, branch `qemu/u334` from `6dff42eda5`, staged)
implements D57 option A1. No wire or schema change: `link.proto` and
`wire.py` are untouched; the existing MSG_RESET carries the notice.

- Coordinator (`pyqemu/link/coordinator.py`, `_partner_notices`,
  `_send_notices`): on an admitted session's DOWN (`_detach`), on a new
  session binding a linked port that an earlier session of the peer
  bound (`_admit` after `_bind`: a reconnect; the first attach of a
  port sends none, its partner holds no state of it) and on the peer's
  RESET notice (`_on_reset`), one MSG_RESET per point-to-point link of
  the peer's bound ports to the partner's bound port: `Envelope.port`
  = the recipient's port id, `vtime_ns` = the coordinator's clock,
  `reset.reason` = `partner <peer>/<port> <down|reconnect|reset>[:
  <detail>]` cut to `MAX_DETAIL`. Only a partner that is admitted,
  WELCOMEd, not DOWN and has the linked port bound gets one. Segment
  ports keep `_segment_event` (no point-to-point notice). Targets are
  collected under `coord._lock`, sent without it, as events: a partner
  over `max_queue_bytes` gets none (its `backpressure`), a failed send
  is the partner's; coordinator `stats['reset_dropped']` and
  `stats['reset_sent']`. Neither session is taken down for a notice.
  Once `Coordinator.close` has started none is sent (its sessions end
  with BYE; the detaches it causes are not partner events).
  Which ports were bound before is `_was_bound`, a per-instance subset
  of the composition's links.
- Ordering: a reconnect notice is queued before the new session's
  WELCOME, and a reset notice before the coordinator reads the
  sender's next frame, so neither overtakes that session's traffic. A
  DOWN notice is sent after the lock is released and may reach the
  partner after a following session's first frames (a flush is
  idempotent; at worst one relearn after a flood). `Port.reset`'s
  docstring tells handlers to be idempotent for that reason.
- `PeerLink` (`pyqemu/link/peer.py`): inbound MSG_RESET after
  WELCOME is validated by `wire.check` (malformed: dropped and
  counted), never answered (an event, also with a `corr_id`); port 0
  (no coordinator → peer session-level meaning is defined) and an
  unbound id are dropped and counted (`stats['dropped']`); a bound
  port's notice is counted (`stats['reset']`) and passed to the new
  optional `Port.reset(reason)` field (default None: counted only); a
  handler exception (a `LinkDown` included) is logged and counted
  (`stats['reset_errors']`) and never ends the session. `notify_reset`
  (peer → coordinator) is unchanged.
- Other endpoints: the C netdev E3 (`net/pyqemu-link.c`, not changed)
  answers an unexpected RESET event by dropping and counting it
  (`rx_drop`/`events_dropped`); a `SimBridge` port gets it through
  `PeerLink` (counted, no handler).
- The P1 switch (`SwitchPeer`) wires each port's `reset` to a per-port
  flush; `pyqemu-vswitch.md` section 14.
- Tests: `tests/pyqemu/test_link.py` `PeerResetNoticeTest` (a
  hand-driven coordinator: handler called with the reason, a port
  without handler counted, handler exceptions contained, port 0 /
  unbound id / `corr_id` / wrong body / payload dropped without an
  ERROR) and `PartnerNoticeTest` (no notice at a first attach; 7
  notices, one per linked port, mapped to the partner's port names, at
  RESET, DOWN and reconnect; none when the partner is down; none under
  backpressure, counted; none at `Coordinator.close`);
  `tests/pyqemu/test_vswitch_peer.py` (section 14, including unequal
  sender/recipient port ids).

## U357 record (transaction attributes across the link, D72)

U357 (2026-12-24, branch `qemu/u357` from `b0e83b1325`, staged)
implements D72 (DX8) options 2+3. No wire or schema change:
`link.proto`, `wire.py`, the coordinator and the C codec are
untouched; no capability is added. Without `attrs=` and without a gate
the behaviour is the one before.

- **Serving side: per-port template.** `LinkPort('regs', 'mmio', 'in',
  region=..., attrs=Attrs(secure=True, requester_id=0x42))`: only a
  serving `mmio` port takes it; the fields are checked against the
  MemTxAttrs bitfields and `unspecified=True` is refused (absence is
  `attrs=None`, the unspecified attributes). `_PortService` passes the
  template to `_peripheral_link_dispatch(..., attrs=)`, and
  `pyqemu_peripheral_dispatch()` dispatches the served request to the
  region with it instead of `MEMTXATTRS_UNSPECIFIED`; the peripheral's
  `read`/`write` get it as their `Attrs`. Details:
  python-peripheral-api.md, U357 notes.
- **Rule.** The serving port's attributes are the ceiling. The link
  carries none today; a future wire attribute (capability
  `'mem.attrs'/1` with a `MemAttrs` message on the mmio/mem requests,
  deferred by D72 until a consumer exists: fan-in DMA masters /
  `requester_id`, RME space, debug access, PCIe/SMMU) may only narrow
  the template, and the coordinator clamps it.
- **Initiator side: C gate.** The initiator's world is filtered
  locally, before its link window, by the generic `pyqemu-attrs-gate`
  sysbus device (`pyqemu/qemu/pyqemu-attrs-gate.c/.h`): the window
  peripheral is mapped only into a view, the gate's mmio 0 is where
  the initiator sees it, `downstream=` the view. Static policy
  `allow-secure`/`allow-nonsecure`, blocked response `MEMTX_ERROR` or
  `raz-wi`; GPIO input 0/1 high denies secure/non-secure in both
  directions, and the named inputs `deny-{secure,nonsecure}-{read,write}`
  deny one direction (U376). This is the D65 firewall-controller hook;
  the ETZPC maps its `deny-nonsecure-read`/`-write` lists one to one.
  The gate's reset clears all levels (tz-ppc precedent, user decision
  2026-12-24), and the controller re-drives them after a reset. An
  incoming migration restores them without a re-drive; `pre_load`
  clears the per-direction levels before the load. A blocked access
  never reaches the window's Python callback, so nothing is queued on
  its `out` port. Unspecified attributes count as non-secure.
- **Tests:** `tests/pyqemu/test_link_port.py`
  `test_served_attrs_through_gate` (two spawned children: B's `regs`
  port with the template, A's `Bridge` behind a secure-only gate, A's
  guest in Secure SVC completes the remote write/read/bus error, B sees
  `secure` and `requester_id` 0x42 and no unspecified link access, A's
  monitor read is blocked and counted), `test_port_attrs_and_gate_local`,
  `test_gate_refused`, `test_link_port_attrs`. Guests and
  `target_attrs`/`initiator_gated` builds: `tests/pyqemu/link_build.py`.
  The U376 per-direction inputs and their migration are covered by
  `tests/pyqemu/test_tz_gates.py` (`test_gate_directions`,
  `test_gate_migration`).

## U393 record (peripheral clock ports; no link change)

U393 (2026-12-25, `90541e25be`) adds clock inputs and outputs to
Python peripherals and wires the STM32MP1 RCC `rtc_ck` output into the
RTC `rtc_ck` input through an IR `ClockRef`.  This is QEMU's qdev clock
tree (`CLOCK_INPUTS`/`CLOCK_OUTPUTS`, `add_peripheral(clocks=)`,
`handle.set_clock`/`clock_hz`, the `clock_changed()` callback), not a
link port: `link.proto`, the coordinator and the codec are unchanged,
no capability is added, and no clock event crosses the link.  A model
that must distribute a frequency across processes still uses an
event-mirrored device state or link messages; details are in
`python-peripheral-api.md` (U393 notes) and `stm32mp1-bringup.md`
(section 6.2).

## Open choices / unverified

- Not implemented: the pipe/stdio transport (deferred by the user
  2026-12-18); a wire conformance suite that drives a foreign peer
  against a minimal reference peer (section 12; how the suite reaches
  a peer outside Python is not decided; U40 record); `mem` and stream
  ports of a Python peripheral and the
  line-level resync on DOWN/RESET/attach (D44 follow-ups; the U217
  record). Holding an early event until its stamp was not taken (D46;
  U301 record).
  The advisory CLOCK sender of performance mode is implemented by U46
  (`PeerLink._ping`: one CLOCK per heartbeat PING from every peer
  without a vclock; synchronization-design.md section 14).
- U326: the vSwitch spelling (`Coordinator.add_segment(name,
  **options)`, `Coordinator.segment`, `EthSegment.attach`/`.status()`/
  `.mac_table()`, the `EthSegment` options and the counter names,
  `pyqemu.link.switch.ForwardingCore`/`Verdict`/`PORT_COUNTERS`) is
  public API per D50: U330 exports `EthSegment` from `pyqemu.link` and
  keeps the `switch` names public in `pyqemu.link.switch`. No pcap
  writer yet. The first `eth` endpoint is E3 (a fork C `netdev`
  backend with `vtime_ns`, D49; its surface, codec, clock, transport,
  lockstep role and build gate are D51-D56; implemented by U329, U329
  record). See section 8 and `pyqemu-vswitch.md` sections 9, 12
  and 13.
- U327: `PeerLink.stream_send(port, data, vtime_ns=None)` (D48; no
  wire or schema change): None stamps the sender's clock as before; an
  explicit uint64 is forwarded as given, on every event of a split UART
  stream. The P1 switch peer is `SwitchPeer`, public API exported from
  `pyqemu.link` by U333 (D58, extending D50's export list; still
  available as `pyqemu.link.switch.SwitchPeer`). P1 is advisory only
  (no `time.lockstep`, no vclock); D47 open item 2 (P1 in
  clock-synchronized mode) stays open, and D55 keeps E3 advisory-only
  too. See `pyqemu-vswitch.md` section 11.
- U334 (D57 A1): the coordinator → peer RESET partner notice and the
  `Port.reset` spelling (an optional dataclass field, default None)
  are implemented (U334 record). Open: no session-level (port 0)
  coordinator → peer RESET is defined (dropped and counted); the E3 C
  netdev drops the notice (it has no MAC state); the DOWN notice can
  trail a following session's first frames (documented, not ordered);
  D47 open item 2 stays open.
- U329: the E3 C `eth` endpoint is decided by D49 and D51-D56
  (section 8): the unstable public QAPI arm `x-pyqemu-link`, a
  build-time generated C codec with no protobuf runtime in the C
  build (D52 amends D33), `QEMU_CLOCK_VIRTUAL` stamps, a chardev
  transport reusing existing chardev TLS/authorization, an
  advisory-only lockstep role, and the default-off
  `--enable-pyqemu-link`/`CONFIG_PYQEMU_LINK` build gate (a build with
  E3 is not TCG-only). Implemented by U329 (U329 record above;
  `pyqemu-vswitch.md` section 13). Still open or untested: TLS
  (`auth=tls` over a TLS chardev), pyqemu-child runs, a guest NIC
  peer, a backend whose NIC peer outlives `netdev_del` (it keeps its
  session and still drives the NIC's link state, as passt and
  vhost-user do); D47 open item 2 stays open.
- U40: the `pyqemu.link.faults` spelling (`FaultTransport(inner,
  faults, pb=None, private=None)` with `.log`, `.acted`, `.faults`;
  `Fault(action, direction='tx', match=None, skip=0, count=1,
  delay=0.0, edit=None)` with the counters `.seen`/`.acted`; the
  action names `drop`, `duplicate`, `reorder`, `delay`, `disconnect`,
  `tamper`, and the log action `held_lost`) is provisional test
  infrastructure, not exported from `pyqemu.link`; the user should
  confirm or rename it before anything outside the tests uses it.
- U39: the `pyqemu.link.bridge` spelling (`SimBridge`, `SimPort`,
  `Simulator`, `drive`, `BRIDGE_CAPS`) is provisional and not exported
  from `pyqemu.link`; it needs a user review before it is public. The
  bridge is on `PeerLink` by user decision; a standalone wire-contract
  implementation (a C shim) remains the path for a simulator outside
  Python. Which real simulator comes first (simavr, Verilator with a C
  shim, Icarus) and whether its toolchain becomes a dependency is open;
  so is the stepping contract for a lockstep simulator and the bridge
  as an initiator.
- No per-address limit on pre-authentication TCP connections (bound:
  16 handshakes per listener, each at most `handshake_timeout`).
- U38 is tested on Linux only (Python 3.14.4, OpenSSL 3.5.5, TLS 1.3
  negotiated): not tested are TLS 1.2, IPv6, a host without
  `SO_PEERCRED` (where every Unix socket needs a token), a real
  second uid, and relay throughput or latency over TLS.
- A frame with `seq` 0 (unset) is treated as a duplicate and dropped.
- Importing `pyqemu.link` imports the `pyqemu` package, whose
  `__init__` imports `pyqemu.process` and so `qemu.qmp`; a link-only
  user needs `qemu.qmp` installed. Not changed in U37.
- The `route.direct` token design is not drafted.
- U45 policy values (quantum, pacing, RTC, skew) were resolved there
  (section 11) and implemented by U47/U48 (sections 12-13).
- Endpoint availability: since U217 a spawned pyqemu child exports the
  `LINK_PORTS` of its Python peripherals (mmio, irq, gpio). Before
  U217 no QEMU peer had ports. The qemu-old prototype
  (`qemu-old/python/pyqemu`) has no link or IPC code: `grep -n -i -E
  "socket|protobuf|link_|chardev"` over its `qemu.pyx`, `test.py`,
  `test.pyx`, `setup.py` and `meson.build` finds only a `chardev`
  library name (`setup.py:91`).
- Sections 1-14 were written before any code (U36; the U213 comparison
  was a read-only analysis). What U37 built and tested is in the U37
  implementation record; anything else in this note is still design
  only.

## References

- `.agents/decisions.md` — D1, D5, D6, D9, D21, D33 (amended by D52),
  D48-D56.
- [`pyqemu-adoption-plan`](pyqemu-adoption-plan.md) — L4 composition,
  interconnect primitives, G1-G4, 1Q track, R12.
- [`renode-model`](renode-model.md) — ExternalControl, CoSimulationPlugin.
- [`qemu-global-state`](qemu-global-state.md) — U34 per-child clocks.
- [`high-level-api`](high-level-api.md) — `Machine.spawn`, `.qmp()`,
  `.peer_id`.
- [`qemu-esp-wifi-bt`](qemu-esp-wifi-bt.md) — esp-emu provenance.
- [`pyqemu-vswitch`](pyqemu-vswitch.md) — U78 L2 switch medium over `eth`
  ports (evaluation; D47-D56, D58 signed; U326 stage 1 built and U330
  export landed, section 10; U327 P1 switch peer and `stream_send`
  `vtime_ns` built, section 11, with `SwitchPeer` exported by U333
  (D58); E3 decisions D51-D56, section 12; E3 implemented by U329,
  section 13).
- `pyqemu/process.py`, `tests/pyqemu/test_subprocess.py`,
  `tests/pyqemu/test_isolation.py` — the landed U34/U35 process model.
- `docs/system/security.rst`, `qapi/char.json`, `chardev/char-socket.c`,
  `system/qtest.c`.
