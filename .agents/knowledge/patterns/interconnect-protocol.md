# Interconnect link protocol (D6 R2)

Store: `qemu:U36` · Epic: E8 · Decisions: D6 (R2 amendment, signed
2026-12-17), D1 (subprocess isolation), D5 (sync semantics), D9
(reference trees), D21 (G3 first), D33 (protobuf runtime) · Input:
`qemu:U213` (read-only variant comparison, user-reviewed) · Status:
design signed. U37 implements the first slice in `pyqemu/link/` with
the normative schema `pyqemu/link/link.proto`: framing, schema,
handshake, the mmio/mem/gpio/irq/stream ports, PING/PONG, BYE, the
coordinator relay and the section 10 rules for deadlines, seq and
framing faults. Not implemented: heartbeat, reconnect, the time
mechanism and the non-local transports (see "U37 implementation
record" and "Open choices" below).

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
| `socketpair` | coordinator-to-child default (as the QMP socketpair, `pyqemu/process.py:18-19`) |
| Unix socket | local peers not started by the coordinator |
| TCP + TLS | remote peers (U38) |
| pipe/stdio | a foreign peer started as a filter process |
| QEMU chardev | one binding: a QEMU-side C endpoint (G1, deferred) reads frames through a chardev backend; the chardev is the transport, not the protocol |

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
  time and counted late. Precedent: esp-emu's advisory `ClockSync` and
  `events_fired_late` (O `$E/proto/esp_cosim.proto:205-243`).
- **Lockstep mode** (capability `time.lockstep`): the coordinator is the
  single time master. It sends CLAIM; from then the peer advances
  virtual time only by GRANT{advance_ns}. Grants are amounts, not
  absolute times, and accumulate. When a peer has used its grants it
  stops in virtual time and sends WAITING{vtime_ns}; it still serves
  port requests at the instant it stands at. The coordinator grants the
  next quantum when every claimed peer is WAITING. Precedent: esp-emu
  `TimeClaim`/`TimeGrant`/`TimeWaiting` (O
  `$E/proto/esp_cosim.proto:482-535`), where a consumer holds the clock;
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

## 8. QEMU-side endpoint and the 1Q track

- **G3 first (D21, `.agents/decisions.md:331-339`).** The first QEMU
  endpoint is an in-process Python peripheral (E6, U26-U30) inside a
  pyqemu child that speaks the link over an fd the coordinator passes
  (a socketpair, as for QMP). E6 has no implementation yet, so no QEMU
  endpoint exists today.
- **U37 proves the protocol without QEMU:** two Python stub peers over
  socketpair and in-process loopback, through the coordinator. It does
  not pull G1 forward.
- **G1** (a C gpio/link device tapping lines with
  `qdev_intercept_gpio_out`, `pyqemu-adoption-plan.md:315`) stays
  deferred until cross-process GPIO/analog is needed. When it lands it
  uses a chardev as its transport binding.
- **Stock `qemu-system-*` children (1Q track,
  `pyqemu-adoption-plan.md:357`)** expose only stock backends. The QEMU
  adapter can map a serial chardev byte stream to a `uart` port. (I) A
  stock chardev carries no virtual timestamp, so such a port is advisory
  only.
- **QMP and qtest relays are not the protocol.** qtest's GPIO intercept
  serves one device per process (`pyqemu-adoption-plan.md:187`) and is
  a test mechanism (G2).
- Python callbacks run on QEMU's main loop (D4). (I) A link MMIO read
  issued from a Python peripheral blocks the vCPU for one relayed round
  trip; the G3 I/O integration with the main loop is decided in E6/U37.

## 9. Control vs data: the U101 boundary

- QMP remains the control channel for QEMU child machines: launch,
  stop, `system_reset`, query. U101 replaces the legacy synchronous
  `QEMUMachine`/`qemu.qmp.legacy` shim (O `pyqemu/process.py:47-55`)
  with an async QMP client.
- The D6 link carries inter-instance data, ports, IRQ/GPIO and time. It
  does not replace QMP lifecycle control; its RESET is a notice, not a
  command.
- Foreign emulators are controlled through their Python adapter/API,
  not QMP.
- Consequence: a spawned machine's `.endpoint` today is the QMP
  connection with the note "D6 adds the link" (O
  `pyqemu/board.py:1677-1682`); the link endpoint is added beside QMP,
  not in its place.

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

Heartbeat interval and miss count are U38 link configuration, not
fixed here.

## 11. Security

- pyqemu runs TCG only. TCG is the non-virtualization use case and
  outside QEMU's security boundary (O `docs/system/security.rst:64-76`).
  A link flaw is therefore not a QEMU security bug, but it is still a
  host-exposure risk.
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
| U38 | TCP/TLS transport, deadlines, heartbeat, reconnect-as-new-session; Python stdlib only, no new dependency under P1 |
| U39 | the first foreign adapter is a wire-spec implementer. Behavioural references: Renode ExternalControl (`$R/src/Renode/Network/ExternalControl/ICommand.cs:17-32`) and CoSimulationPlugin (`$R/src/Plugins/CoSimulationPlugin/Connection/Protocols/ActionType.cs:11-46`), esp-emu co-simulation (`$E/proto/esp_cosim.proto`); licences MIT and Apache-2.0, D9 applies. Verilator needs a small C shim speaking the wire contract |
| U40 | fault-injection transport and the wire conformance suite (section 12) |
| U101 | async QMP control client; link endpoint beside QMP (section 9) |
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
  this implementation.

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

**Protobuf setup (D33 work order):**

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

## Open choices / unverified

- Not implemented by U37: heartbeat, reconnect, Unix/TCP/TLS/pipe
  transports (U38); the conformance suite and fault-injection transport
  (U40); the time mechanism (U45/U47); any QEMU endpoint (G3/E6).
- The relay applies no backpressure: a session's reader thread writes
  the relayed frame to the other session's socket itself, so readers
  blocked on each other's full socket buffers can deadlock in a cycle
  (A's reader waits on B's socket while B's reader waits on A's).
  Loopback buffers are unbounded instead. The relay table is unbounded
  too: an entry lives until its answer or its deadline (a `u32` of
  milliseconds), so a mute target can pin many entries. For U38/U40.
- A frame with `seq` 0 (unset) is treated as a duplicate and dropped.
- Importing `pyqemu.link` imports the `pyqemu` package, whose
  `__init__` imports `pyqemu.process` and so `qemu.qmp`; a link-only
  user needs `qemu.qmp` installed. Not changed in U37.
- TLS and authorization details (certificate layout, authz policy
  format, token lifetime) are U38.
- The `route.direct` token design is not drafted.
- U45 policy values (quantum, pacing, RTC, skew) are open there.
- Endpoint availability: no E6 Python peripheral exists, so no QEMU
  peer can speak the link yet. The qemu-old prototype
  (`qemu-old/python/pyqemu`) has no link or IPC code: `grep -n -i -E
  "socket|protobuf|link_|chardev"` over its `qemu.pyx`, `test.py`,
  `test.pyx`, `setup.py` and `meson.build` finds only a `chardev`
  library name (`setup.py:91`).
- Sections 1-14 were written before any code (U36; the U213 comparison
  was a read-only analysis). What U37 built and tested is in the U37
  implementation record; anything else in this note is still design
  only.

## References

- `.agents/decisions.md` — D1, D5, D6, D9, D21.
- [`pyqemu-adoption-plan`](pyqemu-adoption-plan.md) — L4 composition,
  interconnect primitives, G1-G4, 1Q track, R12.
- [`renode-model`](renode-model.md) — ExternalControl, CoSimulationPlugin.
- [`qemu-global-state`](qemu-global-state.md) — U34 per-child clocks.
- [`high-level-api`](high-level-api.md) — `Machine.spawn`, `.endpoint`.
- [`qemu-esp-wifi-bt`](qemu-esp-wifi-bt.md) — esp-emu provenance.
- `pyqemu/process.py`, `tests/pyqemu/test_subprocess.py`,
  `tests/pyqemu/test_isolation.py` — the landed U34/U35 process model.
- `docs/system/security.rst`, `qapi/char.json`, `chardev/char-socket.c`,
  `system/qtest.c`.
