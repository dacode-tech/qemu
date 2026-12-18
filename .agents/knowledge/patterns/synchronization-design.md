# Synchronization modes and RTC policy (D5)

Store: `qemu:U45` · Epic: E10 · Wave: W14 · Decisions: D5 (signed
2026-12-07; user direction 2026-12-17), D6 (R2 amendment), D1
(subprocess isolation), D4 (main-loop callbacks), D33 (protobuf
schema/codegen) · Input: `qemu:U36` link protocol · Status: design
note for user review; Q1-Q10 resolved by the user 2026-12-17
(section 11); U48 (RTC policy) implemented, recorded in section 12;
no U46/U47 code and no measurement yet.

Markers used below:

- **O** — observed fact with a `path:line` citation.
- **P** — concrete default or work order for U45; the Q1-Q10
  resolutions (section 11) settle those they cover; not implemented.
- **Q** — a choice put to the user for review; each Q below was
  resolved on 2026-12-17 and points to section 11.

D5 fixes the direction: clock-synchronized mode with configurable
quantization and an emulated-timeline RTC by default; performance
mode, host-clock RTC and an explicit skew policy are options
(`.agents/decisions.md:156-165`). The user direction of 2026-12-17
confirmed that performance mode and clock-synchronized mode with
configurable quantization are both to be built. D5's confidence is
low: the numeric values and detailed semantics in this note were
proposals for review; the user reviewed and resolved Q1-Q10 on
2026-12-17 (section 11). U46-U48 implement the resolved semantics; no
code lands from this note.

## When to use

Before U46 (performance mode), U47 (clock-synchronized mode with
quantization and the C virtual-clock hook), U48 (RTC policy) and U49
(accuracy/overhead measurement). U36/D6 owns only the time
*mechanism*: CLAIM/GRANT/WAITING, the coordinator as time master, the
advisory CLOCK heartbeat and the failure rules
(`.agents/knowledge/patterns/interconnect-protocol.md:247-252`,
`:415`). This note owns the *policy*: mode definitions, quantization,
CPU-frequency-aware pacing, RTC semantics, skew policy, reporting and
the measurement contract.

## 1. Constraints and current anchors

- **O** D1 isolates each machine in its own subprocess; there is no
  shared process state between instances (`.agents/decisions.md:128-142`).
  Each child has its own virtual clock (`timers_state`) and icount
  mode, so cross-instance time control is an IPC barrier
  (`.agents/knowledge/patterns/qemu-global-state.md:508-509`,
  `.agents/knowledge/patterns/interconnect-protocol.md:278-280`).
- **O** D4 runs Python callbacks on QEMU's main loop
  (`.agents/decisions.md:144-154`). The U47 hook and its wait/advance
  path must therefore be main-loop driven and must not block the loop
  or hold a lock across a callback that can re-enter QEMU.
- **O** D6 R2 makes the protobuf wire contract normative and
  peer-neutral; P1 uses a minimal frame and a protobuf schema
  (`.agents/decisions.md:176-193`), with the Python `protobuf`
  runtime/codegen scoped to pyqemu (`.agents/decisions.md:524-534`).
- **O** The time message types and fields already exist in the wire
  schema: `MSG_CLAIM`, `MSG_GRANT`, `MSG_WAITING`, `MSG_CLOCK` and
  capability `time.lockstep` (`pyqemu/link/link.proto:51-55`, `:151`);
  `Envelope.vtime_ns` (`pyqemu/link/link.proto:118-120`);
  `Welcome.quantum_ns` reserved for this policy
  (`pyqemu/link/link.proto:191`); and the bodies of Claim, Grant,
  Waiting and Clock (`pyqemu/link/link.proto:247-261`).
- **O** U37 implements the schema but not the time mechanism:
  `time.lockstep` is not advertised and the time messages are dropped
  (`pyqemu/link/wire.py:110-111`, `pyqemu/link/peer.py:29-31`). The
  coordinator's `Clock` callable defaults to 0
  (`pyqemu/link/coordinator.py:243`, `pyqemu/link/endpoint.py:61`) and
  `Welcome.quantum_ns` is hard-coded to 0
  (`pyqemu/link/coordinator.py:173`). U46/U47 replace both.
- **O** U38 (TCP/TLS, heartbeat interval/miss count, reconnect) is
  open. This note assumes only section 6 and section 10 of the
  interconnect note, not U38 implementation detail; heartbeat interval
  and miss count remain U38 link configuration
  (`.agents/knowledge/patterns/interconnect-protocol.md:354-355`).
- **O** The QEMU-side C virtual-clock hook needed by U47 does not
  exist yet: `clock_step` and `clock_set` are gated on
  `qtest_enabled()` (`system/qtest.c:727`, `:764`). This is tracked as
  `qemu:U216`; it is a U47 prerequisite, not part of this note
  (section 7).

## 2. Mode definitions

The composition selects one synchronization mode. **P** The default
is `clock_synchronized` per D5 (`.agents/decisions.md:159-161`);
performance mode is selected explicitly.

| Aspect | `performance` | `clock_synchronized` |
|---|---|---|
| Cross-instance barrier | none | CLAIM/GRANT/WAITING; coordinator grants quanta |
| Pacing | each instance uses its own emulator pacing; independently throttled or unthrottled | virtual time advances only by coordinator grants |
| Time base | each instance's own virtual clock (host-paced by default, or its own icount setting) | composition virtual timeline owned by the coordinator; `reference_hz` converts cycles to ns (section 4) |
| Link time messages | advisory CLOCK heartbeat only | lockstep CLAIM/GRANT/WAITING plus CLOCK heartbeat |
| Determinism | none across instances; skew reported, not bounded | ordered by grant ledger; quantization bounds inter-peer lag |
| Link DOWN | advisory: detach port, continue, report | lockstep: fatal to the run, stop every peer, report |
| Intended use | throughput, loosely coupled devices, host-clock RTC | lockstep co-simulation, emulated-timeline RTC |

### 2.1 Performance mode (`performance`)

- **O** QEMU's virtual clock advances with the host monotonic clock
  while the VM runs unless icount controls it
  (`system/cpu-timers.c:90-99`, `docs/devel/replay.rst:135-140`), and
  each instance may carry its own `-icount` configuration
  (`qemu-options.hx:5361-5380`). Performance mode leaves that entirely
  to the instance.
- **P** No CLAIM, GRANT or WAITING message is sent. If the link is up,
  time synchronization is advisory: peers run at their own pace and
  send CLOCK heartbeats carrying cumulative `events_late`,
  `max_lateness_ns` and `events_dropped`
  (`.agents/knowledge/patterns/interconnect-protocol.md:255-260`).
  An event whose `vtime_ns` is already in the receiver's past is
  applied at the receiver's current time and counted late.
- **P** The API selects the mode and reports the effective pace
  (section 6): mode, no barrier, the instance's pacing source
  (host-paced default virtual clock, fixed icount shift, adaptive
  icount), observed `virtual_ns` per host second, and skew counters.
  "Unthrottled" means no cross-instance barrier and no forced common
  rate; it does not mean the guest clock is disabled, and a
  subsequently chosen `-icount` on one instance is a local throttle
  that is reported.

### 2.2 Clock-synchronized mode (`clock_synchronized`)

- **O** The coordinator is the single time master
  (`.agents/knowledge/patterns/interconnect-protocol.md:261-270`:
  "here only the coordinator may hold it"). It sends CLAIM; from then
  a peer advances virtual time only by `GRANT{advance_ns}`. Grants
  are amounts, not absolute times, and accumulate. When a peer has
  used its grants it stops in virtual time and sends
  `WAITING{vtime_ns}`; it still serves port requests at the instant
  it stands at. The coordinator grants the next quantum when every
  claimed peer is WAITING.
- **P** One **quantum** is one interval of the composition's reference
  time base (section 3). The peer executes freely inside the quantum,
  including timers due before the boundary; at the grant boundary its
  virtual clock stops and it waits for the next GRANT. The barrier at
  each quantum boundary is the synchronous point; events between
  boundaries run independently and are bounded by the quantization
  lag.
- **P** A peer drives its virtual clock through the U47 C hook
  (`qemu:U216`) in the normal run path. The qtest commands are not a
  substitute:
  - **O** `clock_step`/`clock_set` exist only when `qtest_enabled()`
    (`system/qtest.c:727`, `:764`) and call
    `qemu_clock_advance_virtual_time` (`:744`, `:771`).
  - **O** `qemu_clock_advance_virtual_time` itself exists for external
    delegation of time (qtest, icount or another source), runs virtual
    timers and forbids reversing time (`include/qemu/timer.h:240-253`,
    `util/qemu-timer.c:701-717`), but is not exposed as a run-path
    hook outside qtest.
- **P** Wait state is non-blocking from the main loop: while WAITING,
  the peer serves link port requests and QMP/main-loop work; it wakes
  on GRANT or shutdown and must not hold the BQL across the wait
  (D4, `.agents/decisions.md:144-154`). This is U47 work and needs
  review with the C hook.
- **P** A composition with one claimed peer has a vacuous barrier: the
  coordinator still grants quanta to that peer, so the behavior is a
  locally quantized virtual clock with the same hook and reporting.

## 3. Quantization

### 3.1 Unit

- **O** The wire carries nanoseconds: `Grant.advance_ns`
  (`pyqemu/link/link.proto:249-251`), `Welcome.quantum_ns`
  (`:191`) and `Envelope.vtime_ns` (`:118-120`). QEMU exposes virtual
  time in ns (`include/qemu/timer.h:106`) and
  `qemu_clock_advance_virtual_time` takes a target in ns
  (`include/qemu/timer.h:253`, `util/qemu-timer.c:701`).
- **P** The wire quantum is always **ns**. Configuration accepts
  either `quantum_ns` or `quantum_cycles`, never both. `cycles` always
  means cycles of the composition reference frequency (section 4),
  never local CPU cycles. Conversion is deterministic:
  `quantum_ns = ceil(quantum_cycles * 1_000_000_000 / reference_hz)`,
  and the applied `quantum_ns` is reported back.
- **Q** (resolved — section 11, Q1) Alternative: expose only
  `quantum_ns` and drop the cycles convenience. Keeping both is
  proposed because the user named "cycles or quantized interval" and
  cycles are natural at a known reference clock. Resolution: accept
  `quantum_ns` or `quantum_cycles`, never both.

### 3.2 Range and default

- **P** Proposed default: **1,000,000 ns (1 ms)**.
- **P** Proposed accepted range: **1,000 ns (1 µs) to 1,000,000,000 ns
  (1 s)**, inclusive, after conversion; reject out-of-range values
  before launching any peer (no silent clamp).
- **Q** (resolved — section 11, Q1) Alternatives to review: a
  100 µs default for finer device co-simulation (if U49 shows loopback
  barrier overhead is small), or 10 ms for long-run throughput.
  Default and floor are starting points for U49 to measure; U45 does
  not claim them as measured. Resolution: 1 ms is the default, 1 µs..1 s
  the accepted range; the 100 µs and 10 ms alternatives are not the
  default, and U49 may measure and recommend revised defaults.
- **P** Reject `quantum_cycles <= 0`, `reference_hz <= 0`, and a
  conversion that rounds to 0 ns.

### 3.3 Accuracy/overhead tradeoff

- Quantization bounds the lag between peers that execute the same
  quantum: worst-case inter-peer virtual-time skew at an event is one
  quantum, so a smaller quantum tightens causality and event
  lateness.
- Barrier cost scales with the inverse of the quantum: each quantum
  costs one coordinator round trip per peer, a vCPU stop/exit and a
  restart on GRANT, coordinator bookkeeping per grant, and heartbeat
  traffic. Smaller quantum means more barriers, more coordinator CPU
  and more vCPU exits; larger quantum means coarser ordering and less
  overhead.
- With 1 ms and a 100 MHz reference, one quantum is 100,000 reference
  cycles; at 800 MHz it is 800,000 reference cycles. Both peers still
  receive the same **ns** grant; only the cycle count differs
  (section 4).

### 3.4 Relation to TCG icount

- **O** icount counts executed instructions and computes
  `QEMU_CLOCK_VIRTUAL` from them; it is not cycle-accurate
  (`docs/devel/tcg-icount.rst:10-33`) and is incompatible with
  multi-threaded TCG (`:18`). A fixed `shift=N` maps one instruction
  to `2^N` ns (precise mode); `shift=auto` adapts the shift against
  host real time (adaptive mode) (`include/exec/icount.h:12-23`,
  `:49-57`; `accel/tcg/icount-common.c:56-64`, `:169-208`, `:418-490`),
  with a maximum shift of 10 (`accel/tcg/icount-common.c:49`) and an
  initial adaptive shift of 3 (`:472`).
- **P** In clock-synchronized mode the coordinator owns virtual-time
  progress. Fixed-shift icount is compatible in principle because its
  instruction-to-ns conversion is fixed and the grant boundary still
  stops execution. Adaptive `shift=auto` must be rejected in
  clock-synchronized mode: its host-wall feedback changes the
  instruction-to-time rate behind the time master's back
  (`docs/devel/tcg-icount.rst:31-33`,
  `accel/tcg/icount-common.c:169-208`).
- **P** Idle warp must be controlled. `icount_start_warp_timer` lets
  QEMU advance virtual time from `QEMU_CLOCK_VIRTUAL_RT` while CPUs
  are idle, and skips that only under `qtest_enabled()`
  (`accel/tcg/icount-common.c:292-340`). In lockstep, idle time must
  also come from grants. U47 must either route warp through the grant
  ledger or reject icount with clock-synchronized mode in the first
  slice; proposal: reject `shift=auto` always, and reject or disable
  autonomous warp for icount under lockstep until the hook covers it.
- **Q** (resolved — section 11, Q7) Whether the first
  clock-synchronized slice supports icount at all, or requires it to
  be off until the hook integrates warp and idle time, is a U47 design
  choice for the user. Resolution: reject adaptive `shift=auto`; fixed
  `shift=N` and idle-warp integration or rejection remain for the U47
  hook design (`qemu:U216`/`qemu:U222`, pending review).

## 4. CPU-frequency-aware pacing

The requirement is that a 100 MHz core must not outrun an 800 MHz
core.

- **O** TCG is not cycle-accurate: QEMU does not model instruction
  latency (`docs/devel/tcg-icount.rst:10-15`). QOM `Clock` objects
  model clock distribution, not CPU instruction throughput; their
  state is a period in units of 2^-32 ns with `_hz` helpers
  (`docs/devel/clocks.rst:7-8`, `:56-57`, `:71-72`;
  `include/hw/core/clock.h:78`, `:241`). pyqemu exposes source clocks
  as `Machine.clock(name, hz)` and `Clock.hz`
  (`pyqemu/board.py:1217-1234`, `:549-552`). A declared core
  frequency is therefore a **pacing parameter**, not a model of
  instruction timing.
- **P** The shared pacing rule in clock-synchronized mode: the
  coordinator grants the same **virtual ns** to every claimed peer.
  It never grants equal counts of each peer's own core cycles. The
  time base is the composition's virtual timeline; the 100 MHz core
  cannot outrun the 800 MHz core because neither advances virtual time
  beyond its grant ledger. The local declaration only maps virtual
  time to that core's clock ticks.
- **P** The **reference frequency** `f_ref` is the single frequency
  used to convert `quantum_cycles` to ns and to report cycle counts.
  Derivation order, proposed:
  1. explicit `reference_hz` in the composition's sync configuration
     (always wins);
  2. otherwise the minimum positive CPU/core clock frequency declared
     across the peers (the slowest core defines an integral reference
     cycle: for 100 MHz and 800 MHz, `f_ref = 100 MHz`, one reference
     cycle = 10 ns, and the 800 MHz peer runs 8 local ticks per
     reference cycle);
  3. otherwise 1 GHz (1 cycle = 1 ns), logged as a default source when
     cycles are used.
- **Q** (resolved — section 11, Q2) Alternatives: require explicit
  `reference_hz` whenever `quantum_cycles` is used (no fallback), or
  let the coordinator's declared clock be the default. Proposal is the
  slowest-peer derivation because it cannot let a fast core set the
  grid past a slow core, with an explicit override for cases where the
  declared clocks are not the pacing intent. Resolution: take the
  derivation as proposed; forcing explicit `reference_hz` whenever
  cycles are used was not taken.
- **P** Virtual vs host wall clock:
  - Clock-synchronized mode paces the **virtual** timeline. Host wall
    time does not change grants by default; peers may execute faster
    or slower than wall time. Wall-clock pacing of grants (a
    real-time target ratio) is **not** proposed in this slice.
  - Performance mode reports effective pace against the host wall
    clock (`virtual_ns` per host second) because each instance uses
    its own emulator pacing (`system/cpu-timers.c:90-99`).
- **Q** (resolved — section 11, Q8) Whether to add optional
  wall-clock pacing of the coordinator's grants (a real-time mode)
  later; not included now. Resolution: not in this slice (pure
  virtual-time lockstep); follow-up filed as `qemu:U223`, to revisit
  after U47/U49.

## 5. RTC semantics

### 5.1 Current QEMU behavior (observed)

- `rtc_clock` is a global `QEMUClockType` chosen at startup
  (`system/rtc.c:47`); the default is `QEMU_CLOCK_HOST`
  (`system/rtc.c:146`). `-rtc base=utc|localtime|<datetime>` sets the
  base date and `clock=host|rt|vm` sets the clock
  (`system/rtc.c:150-174`, `qemu-options.hx:5334-5355`).
  `clock=vm` sets `rtc_clock = QEMU_CLOCK_VIRTUAL`
  (`system/rtc.c:168-169`), and `qemu-options.hx:5346-5355`
  recommends `clock=vm` with icount to preserve determinism.
- `qemu_ref_timedate` computes the RTC value from `rtc_clock`; for
  `QEMU_CLOCK_VIRTUAL` it adds `rtc_ref_start_datetime` to the virtual
  clock (`system/rtc.c:50-69`). `base=<datetime>` sets
  `rtc_ref_start_datetime` (`system/rtc.c:111-139`).
- RTC device models read `rtc_clock`: mc146818 uses it for time and
  timers (`hw/rtc/mc146818rtc.c:88`, `:754-763`, `:935-936`), PL031
  computes its tick offset and timer from it (`hw/rtc/pl031.c:62`,
  `:190-204`). Common helpers are `qemu_get_timedate` and
  `qemu_timedate_diff` (`include/system/rtc.h:29-56`).
- Device reset does not reload the date from the host: mc146818
  `rtc_reset_enter`/`rtc_reset_hold` clear register/IRQ state only
  (`hw/rtc/mc146818rtc.c:987-1013`); PL031 sets its tick offset once
  in init (`hw/rtc/pl031.c:190-204`) and has no host-date reset.

### 5.2 Policy

- **P** **Default: emulated-timeline RTC** (D5,
  `.agents/decisions.md:159-161`). All peers in a composition receive
  the same composition epoch/base and run with `-rtc
  clock=vm[,base=<epoch>]` (or the equivalent through the pyqemu
  launcher). Guest RTC = epoch + emulated virtual time
  (`system/rtc.c:50-59`). Under clock-synchronized mode the virtual
  timeline is the granted one, so all peers' RTCs agree at barrier
  instants. Under performance mode each peer's `clock=vm` still
  follows that peer's own virtual clock, so RTCs drift apart with
  instance skew; that drift is reported, not hidden.
- **P** **Option: host-clock RTC**, selected explicitly. Mapping to
  `-rtc clock=host` (wall clock reflecting host system time/NTP; the
  QEMU default, `system/rtc.c:146`, `qemu-options.hx:5341-5345`).
  It runs independently of the emulated timeline and independently
  across peers; peers' RTCs can disagree and can jump on host NTP
  changes. Allowed only when chosen; U47 must not treat it as
  emulated timeline state. **Q** (resolved — section 11, Q9):
  whether to also expose QEMU's monotonic `-rtc clock=rt`
  (`system/rtc.c:166-167`) as a third option; proposal is to keep
  `host` and `emulated` (`vm`) only for now. Resolution: host-clock
  RTC accepted and explicitly selectable; `rt` is not exposed now.
- **P** **Time master and epoch**: the coordinator is the single time
  master (`.agents/knowledge/patterns/interconnect-protocol.md:261-270`).
  For emulated-timeline RTC the coordinator owns the epoch and the
  virtual-time reference. The CLOCK heartbeat carries the sender's
  `vtime_ns` in the envelope (`pyqemu/link/link.proto:118-120`) and
  cumulative `events_late`, `max_lateness_ns`, `events_dropped`
  (`:257-261`). U46/U47 must supply real coordinator time and a real
  `Welcome.quantum_ns` in place of the current 0 defaults
  (`pyqemu/link/coordinator.py:173`, `:243`,
  `pyqemu/link/endpoint.py:61`).
- **P** **Initial offset (U48)**: composition RTC configuration:
  `mode = "emulated" | "host"` (default `emulated`),
  `base`/`epoch` (ISO datetime as accepted by QEMU `-rtc base=`, or a
  signed offset in seconds from the Unix epoch; non-zero values are
  supported), and an optional `offset_s` (default 0) relative to the
  epoch. `-rtc base=<datetime>` in QEMU already expresses a non-zero
  start (`system/rtc.c:111-139`, `qemu-options.hx:5335-5339`).
  Proposed default when no epoch is configured: the coordinator
  captures one host UTC timestamp at composition start and passes
  that same `-rtc base=<datetime>,clock=vm` string to every peer, so
  peers agree without user input. For reproducible runs the user sets
  a fixed epoch.
- **Q** (resolved — section 11, Q3) Default epoch source:
  coordinator-captured host UTC at start versus a fixed reproducible
  constant (e.g. 1970-01-01 or 2000-01-01). The proposal is
  coordinator-captured now, with a configured fixed epoch for
  determinism. Resolution: coordinator captures host UTC once at
  composition start and passes the identical explicit
  `-rtc base=<datetime>,clock=vm` string to every peer (not per-peer
  `base=utc`, which would capture different instants); a fixed epoch
  gives reproducibility.
- **P** **Reset behavior (U48)**:
  - A per-instance machine reset (`Machine.reset`, `pyqemu/board.py:1355-1365`)
    resets device state; it must preserve the emulated timeline and
    the RTC value, and must not re-run host-date initialization or
    jump to host time. This matches QEMU device reset today
    (`hw/rtc/mc146818rtc.c:987-1013`, `hw/rtc/pl031.c:190-204`).
  - A composition run starts at `epoch + offset_s` when virtual time
    is 0.
  - A full composition restart or a new link session re-applies the
    epoch and offset. Reconnect is a new session with no state replay
    (`.agents/knowledge/patterns/interconnect-protocol.md:352`), so a
    reconnected peer restarts its guest/port state and re-applies the
    configured epoch.
  - The link `MSG_RESET` is a notice, not a command
    (`.agents/knowledge/patterns/interconnect-protocol.md:331-333`,
    `pyqemu/link/link.proto:263-265`). **Q** (resolved — section 11,
    Q4): whether a coordinator reset notice rewinds the emulated epoch
    to `epoch + offset_s` or only notifies; proposal is **no rewind**
    on a notice, rewind only on a new composition run. Resolution: no
    rewind; a new composition run/restart or a reconnected peer
    re-applies `epoch + offset_s`; snapshot/migration is separate.

### 5.3 Explicit skew policy

Skew is the difference between a peer's virtual time (`vtime_ns`) and
the coordinator's master timeline (and between peers), plus event
lateness. `max_lateness_ns`, `events_late` and `events_dropped`
already have counter fields in the CLOCK message
(`pyqemu/link/link.proto:257-261`); section 6 applies a late event at
the receiver's current time and counts it
(`.agents/knowledge/patterns/interconnect-protocol.md:255-260`).

- **P** **Clock-synchronized (lockstep):** skew is a correctness
  invariant, not a correction to hide. The coordinator checks each
  peer's WAITING/reported `vtime_ns` against its grant ledger; a
  mismatch, or an event later than the quantum tolerance, fails the
  run and reports it (consistent with lockstep link-DOWN fatal,
  section 7). Do not slew or step a peer's virtual time at runtime;
  the clock API only moves forward (`include/qemu/timer.h:248-253`).
- **P** **Performance (advisory):** observe and report only. Report
  per peer `virtual_ns` per host second, coordinator-vs-peer skew,
  `events_late`, `max_lateness_ns` and `events_dropped`; log at
  WARNING level (Python `logging`) when skew exceeds the configured
  `max_skew_ns` (section 11, Q5). No correction. Host-clock RTC drift
  is reported separately and never corrected by the emulated
  timeline.
- **Q** (resolved — section 11, Q5) D5 leaves an explicit skew
  policy an option. Proposed knobs: `skew_policy = report | fail`
  (default `report`; lockstep invariant always fails regardless), and
  optional `max_skew_ns` threshold. Resolution: `skew_policy =
  report` default — in performance mode report only and log at
  WARNING level (Python `logging`) when skew exceeds the configured
  `max_skew_ns` threshold; no abort or failure in performance mode.
  Lockstep invariant mismatch or late event still fails the run
  regardless of threshold.

### 5.4 Interaction with the modes

| Mode | Emulated-timeline RTC (default) | Host-clock RTC (option) |
|---|---|---|
| `clock_synchronized` | shared epoch + granted timeline; RTC agrees at barriers | each peer follows host time independently; RTC may disagree; explicit choice only |
| `performance` | each peer follows its own host-paced virtual clock; RTC drifts with skew and is reported | stock `-rtc clock=host` behavior; no cross-instance timeline |

## 6. Configuration and API sketch

This is a pyqemu harness/coordinator and QEMU-launch-argument sketch,
not a committed QEMU public interface change. No C or Python code is
written by U45.

Current anchors:

- **O** `Machine.spawn` accepts only a fixed option set (`datadir`,
  `ram_size`, `props`, `build_args`, `pythonpath`, timeouts;
  `pyqemu/board.py:114-116`, `:1431-1468`, `:1497-1498`), and its
  child builds the QEMU args in `_child_main` (`pyqemu/board.py:1793-1832`).
  `MachineProcess` takes arbitrary QEMU arguments
  (`pyqemu/process.py:235-250`) and exposes QMP `command`
  (`pyqemu/process.py:445`). `SpawnedMachine.endpoint` is today QMP,
  with the note that D6 adds the link (`pyqemu/board.py:1678-1682`).
- **O** The link coordinator is already per-instance (no module-global
  state, `pyqemu/link/coordinator.py:27-28`), has a clock callable
  (`:243`) and sends `Welcome.quantum_ns` (`:173`).

**P** Sketch (names indicative; U46-U48 decide exact spelling, the
user reviews the shape):

- A composition-level `SyncPolicy` (one instance, not a global):
  - `mode`: `"clock_synchronized"` (default) or `"performance"`.
  - `quantum_ns: int | None` (default 1_000_000) or
    `quantum_cycles: int | None`, exactly one; validated range
    1_000..1_000_000_000 ns after conversion.
  - `reference_hz: int | None` (section 4 derivation).
  - `rtc`: `mode` (`"emulated"` default, `"host"`), `base`/`epoch`
    (optional datetime or signed seconds offset), `offset_s` (default
    0).
  - `skew`: `policy` (`"report"` default; no abort/failure in
    performance mode), optional `max_skew_ns` threshold (section 11,
    Q5).
  - `claim_timeout_ms` for the lockstep start gate (configurable,
    default 5,000 ms; section 7 and section 11, Q6).
- Per-instance plumbing: a `sync=`/`rtc=` option on the spawn or
  composition API, translated by U46-U48 into QEMU `-rtc` arguments,
  any fixed `-icount` argument, and the U47 hook configuration. The
  current `_SPAWN_OPTS`/`_child_main` path must carry these; that is
  U46/U47/U48 work.
- Effective-pace and skew reporting (also the U49 data source): a
  coordinator/link status call returning, per peer and for the
  composition:
  - `mode`, `barrier_active`, `quantum_ns`, `reference_hz`,
    `virtual_ns`, `host_monotonic_ns`, `virtual_to_host_ratio`,
    `effective_hz` (virtual ns/s over a measured window), `waiting`,
    `grants_received`, `grant_ledger_ns`, `last_grant_seq`;
  - `skew_ns` (peer vs coordinator at observation), `events_late`,
    `max_lateness_ns`, `events_dropped`, and effective guest RTC
    time/mode.
- Validation before launch: reject an out-of-range quantum, both
  `quantum_ns` and `quantum_cycles`, an invalid `reference_hz`,
  `clock_synchronized` without negotiated `time.lockstep`, and
  `clock_synchronized` with adaptive `-icount shift=auto`. Fail
  explicitly rather than silently degrading to performance mode.
- **P** Hook state is per machine/process (D1 subprocess isolation;
  no new mutable global), and Python callbacks follow D4 (main loop
  only, `.agents/decisions.md:144-154`).

## 7. Failure and lifecycle behavior

Per interconnect section 10
(`.agents/knowledge/patterns/interconnect-protocol.md:341-355`):

| Condition | Performance (advisory) | Clock-synchronized (lockstep) |
|---|---|---|
| link DOWN (no PONG/traffic in the heartbeat window) | port detached; run continues and reports it (`:351`) | fatal to the run; coordinator stops every peer (QMP or adapter) and reports failure (`:350`) |
| request deadline expires | requester raises local timeout; late response discarded/counted (`:345`) | same; a peer still serves port requests at its current instant (`:265-266`) |
| duplicate `seq` | frame discarded and counted (`:347`) | same |
| gap/reorder in `seq` or framing fault | link DOWN (`:348-349`) | link DOWN, fatal (`:348-349`, `:350`) |
| reconnect | new session: HELLO, new `seq` from 1, no state replay, ports restart from reset (`:352`) | not a silent resume; proposal: fail the lockstep run, require a new composition run / fresh claim (`:352`, `:350`) |
| declared peer absent / not attached | port requests get `ERR_CLOSED`; advisory run continues and reports (`:482-483`) | **P**: all declared peers must send CLAIM within `claim_timeout_ms` before the first GRANT; timeout is a fatal run abort |
| single claimed peer | no barrier | vacuous barrier; coordinator still grants quanta |

- **P** Missing declared peers in clock-synchronized mode are not
  silently excluded from the barrier. The participant set is the
  composition declaration; a peer that does not claim before the start
  gate fails the run, because a silent continue would let an
  accidental missing peer masquerade as a complete lockstep run.
- **Q** (resolved — section 11, Q6) Whether `claim_timeout_ms`
  is configurable (proposed 5,000 ms) or fixed by the link, and
  whether a composition may explicitly mark an optional peer as
  non-participating in the barrier. Resolution: configurable with
  default 5,000 ms; timeout is fatal; no optional non-participating
  peer marker in v0 (a peer that should not participate is not
  declared).
- **O** Reconnect, heartbeat interval and miss count are U38 work and
  are not fixed here (`.agents/knowledge/patterns/interconnect-protocol.md:354-355`,
  `:537-539`). The requirements above are policy constraints on U38/U47
  integration, not a claim about U38's implementation.

### U47 prerequisite: C virtual-clock hook (`qemu:U216`)

- **O** Outside qtest there is no hook to stop QEMU's virtual clock at
  a grant boundary. `clock_step` and `clock_set` are gated on
  `qtest_enabled()` (`system/qtest.c:727`, `:764`) and call
  `qemu_clock_advance_virtual_time` (`:744`, `:771`).
- **O** The underlying primitive exists and is documented for
  delegated time control (`include/qemu/timer.h:240-253`,
  `util/qemu-timer.c:701-717`), and virtual timers run inside it
  (`util/qemu-timer.c:711-714`).
- **P** U47 adds a fork C virtual-clock hook, reachable from a normal
  pyqemu child, that can stop the peer at a grant boundary, advance it
  by a granted amount, and wake on the next GRANT through the main
  loop (D4). It must be per machine/process (no module-global state
  that breaks two instances), must not hold the BQL while WAITING on
  the link, and must cover or disable icount idle warp
  (`accel/tcg/icount-common.c:292-340`). This is recorded as U47
  prerequisite `qemu:U216`, not implemented by this note.
- **Q** (resolved — section 11, Q10) The C hook's exact
  interface and whether it is fork-only or upstream-shaped needs user
  review before U47 code, as does any new QEMU-side option it uses.
  Resolution: design delegated to heavy task `qemu:U222` (wave
  `qemu:W15`); `qemu:U216` remains the U47 prerequisite and no U47
  code lands until that interface design is reviewed and accepted. The
  interface itself is not decided in this note.

## 8. Work order for U46-U48

| Node | Must implement from this note | Does not implement |
|---|---|---|
| U46 `performance` | mode selection, per-instance pacing pass-through, no barrier, advisory CLOCK heartbeat and effective-pace reporting; RTC mode selection plumbing | C hook, lockstep grants |
| U47 `clock_synchronized` | coordinator time master (CLAIM/GRANT/WAITING, CLOCK, real `quantum_ns` and clock values), quantization config/validation, `reference_hz` propagation, C virtual-clock hook (`qemu:U216`), fixed-shift/adaptive icount rule, lockstep failure and claim timeout, wait state on main loop, pace/skew reporting | RTC epoch/offset/reset policy (U48) |
| U48 RTC | composition epoch/base/offset, emulated `-rtc clock=vm` default on every peer, host option, per-instance reset preservation, composition restart/reconnect epoch application, RTC reporting | performance/lockstep timing engine |

**P** No code lands before U45 review; U46-U48 land against this note
and U48 records any divergence in its implementation note.

## 9. Measurement plan for U49

No result is recorded here; this defines what U46-U48 must expose so
U49 can measure and report.

### 9.1 Data U46-U48 should expose

- From the status call (section 6) and coordinator counters:
  - requested and applied `quantum_ns`/`quantum_cycles`,
    `reference_hz`, `mode`, `barrier_active`;
  - barrier count, grant round-trip latency (coordinator monotonic
    time from last peer GRANT send to all WAITING), wait time per
    peer, grants per peer, actual virtual elapsed and host wall
    elapsed, `virtual_to_host_ratio`, `effective_hz`;
  - per-peer and coordinator CPU time (user/system), process RSS,
    vCPU exits/grants where measurable;
  - skew: signed peer-vs-coordinator `vtime_ns` at barrier, max/mean
    observed skew, `events_late`, `max_lateness_ns`,
    `events_dropped` (CLOCK fields,
    `pyqemu/link/link.proto:257-261`);
  - RTC: mode, effective RTC time per peer, difference between peers
    in emulated mode, difference from host in host mode, and results
    of an initial non-zero offset and a per-instance reset check.
- Keep these counters in the coordinator/link/harness (and the U47
  hook where needed), not a public QEMU interface change.

### 9.2 What U49 records

- **Hardware/environment**: host CPU model and core count, frequency
  scaling/governor, CPU quota/cpuset or cgroup limits, kernel,
  memory, QEMU commit and build configuration (TCG), Python/protobuf
  versions, number of peers, transport (loopback/socketpair first;
  U38 TCP/TLS later if available), background load.
- **Commands**: exact build/test commands, QEMU launch arguments
  (`-rtc`, `-icount`, sync options, hook options), composition
  configuration, workload, duration, number of repetitions, and the
  script path that produced each run.
- **Quantization sweep**: modes (performance, clock-synchronized);
  quanta proposed for the sweep: 1 µs, 10 µs, 100 µs, 1 ms, 10 ms
  (U49 may refine); reference pairs including 100 MHz vs 800 MHz
  cores; RTC modes emulated and host; two or more peers. Record
  requested vs applied quantum.
- **Accuracy/overhead outputs**: barrier latency p50/p95/max,
  barrier rate, actual skew max/mean/p95, event lateness counters,
  virtual-vs-host rate drift, CPU user/sys for coordinator and each
  peer, CPU% and RSS, and the invariant checks: no peer advances
  virtual time beyond its grant ledger; emulated RTC peers agree at
  barriers within tolerance; RTC reset preserves the emulated
  timeline; host RTC follows host within measured jitter.
- **Report**: results go in a separate U49 measurement note with the
  hardware, commands, quantization values, skew and overhead tables;
  U49 may then recommend revised defaults to the user.

## 10. Open choices for user review (resolved 2026-12-17)

All ten were resolved by the user on 2026-12-17; the full resolutions
are in section 11. The comparisons below stay as rationale.

1. **Q1 — quantization default and range**: proposed 1 ms default,
   1 µs..1 s accepted, wire in ns, cycles accepted at the reference
   frequency; alternatives 100 µs or 10 ms defaults. Resolved as
   proposed (section 11, Q1).
2. **Q2 — reference frequency**: proposed explicit `reference_hz`,
   else the slowest declared peer core clock, else 1 GHz with a
   warning; alternative is forcing an explicit value whenever cycles
   are used. Resolved as proposed (section 11, Q2).
3. **Q3 — RTC default epoch**: proposed coordinator-captured host UTC
   at composition start, with a configured fixed epoch for
   reproducible runs; alternative is a fixed constant default. Resolved
   as discussed: coordinator captures host UTC once and passes the
   identical explicit `-rtc base=<datetime>,clock=vm` string to every
   peer; fixed epoch configurable for reproducibility (section 11, Q3).
4. **Q4 — reset semantics**: proposed per-instance reset preserves the
   emulated timeline/RTC; new composition run or reconnect re-applies
   `epoch + offset_s`; a link RESET notice does not rewind. Resolved
   as proposed; snapshot/migration is separate (section 11, Q4).
5. **Q5 — skew policy**: proposed report-only in performance,
   invariant-fail in lockstep; whether a numeric `max_skew_ns` abort
   threshold is wanted. Resolved: `report` default, WARNING log above
   `max_skew_ns` in performance mode, no abort there; lockstep still
   fails on invariant mismatch or late event (section 11, Q5).
6. **Q6 — lockstep start/absence**: proposed fatal if a declared peer
   does not CLAIM within a 5 s timeout; configurable timeout and
   optional non-participating peer are open. Resolved as proposed:
   configurable default 5,000 ms, fatal; no optional non-participating
   peer marker in v0 (section 11, Q6).
7. **Q7 — icount under lockstep**: proposed reject `shift=auto`; fixed
   shift and idle-warp integration (or rejection) are open for U47.
   Resolved as proposed; fixed shift and idle-warp integration or
   rejection remain for the U47 hook design (`qemu:U216`/`qemu:U222`,
   pending review) (section 11, Q7).
8. **Q8 — wall-clock pacing of grants**: proposed not included (pure
   virtual-time lockstep); optional later real-time mode. Resolved: not
   in this slice; follow-up `qemu:U223` to revisit after U47/U49
   (section 11, Q8).
9. **Q9 — host-clock option mapping**: proposed `host` only (QEMU
   `-rtc clock=host`), not exposing monotonic `rt` yet. Resolved as
   proposed: host option accepted and explicitly selectable, emulated
   timeline remains default, `rt` not exposed now (section 11, Q9).
10. **Q10 — U47 C virtual-clock hook interface** (`qemu:U216`): must
    be designed and reviewed before code; not decided here. Resolved:
    design delegated to `qemu:U222` (wave `qemu:W15`); `qemu:U216`
    remains the U47 prerequisite; no U47 code lands until that
    interface design is reviewed and accepted; the interface itself is
    not decided in this note (section 11, Q10).

## 11. Resolutions (user, 2026-12-17)

The user reviewed section 10 on 2026-12-17 and resolved Q1-Q10. These
resolutions settle the detail semantics above; the option comparisons
remain as rationale.

1. **Q1 — quantization default and range.** Taken as recommended:
   default quantum 1,000,000 ns (1 ms); accepted range
   1,000-1,000,000,000 ns inclusive after conversion; wire always ns;
   accept `quantum_ns` or `quantum_cycles` (never both) at the
   reference frequency; reject out-of-range, non-positive or
   conversion-to-0 values before launch. The 100 µs and 10 ms
   alternatives are not the default; U49 may measure and recommend
   revised defaults.
2. **Q2 — reference frequency.** Taken as recommended: explicit
   `reference_hz` wins; else the minimum positive declared CPU/core
   clock across peers; else 1 GHz logged as a default source. Forcing
   explicit `reference_hz` whenever cycles are used was not taken.
3. **Q3 — RTC default epoch and configuration.** Recorded as
   discussed: the epoch is configurable in the composition config
   (`epoch`/`base` — ISO UTC datetime as accepted by QEMU `-rtc
   base=` or signed seconds from the Unix epoch — and `offset_s`,
   default 0). Default when no epoch is configured: the coordinator
   captures host UTC **once** at composition start and passes the
   identical explicit `-rtc base=<datetime>,clock=vm` string to every
   peer (not per-peer `base=utc`, which would capture different
   instants). A fixed epoch gives reproducibility. Source facts: QEMU's
   `-rtc base=<datetime>` parses second-resolution UTC into
   `rtc_ref_start_datetime` (`system/rtc.c:111-139`), defaults that to
   host startup time (`system/rtc.c:146-147`), `clock=vm` selects
   `QEMU_CLOCK_VIRTUAL` (`system/rtc.c:169`), and
   `qemu_ref_timedate()` computes base + virtual time
   (`system/rtc.c:50-59`); QEMU has only a per-process base, no
   composition epoch; `-rtc` options are documented at
   `qemu-options.hx:5334-5355`. `Machine.spawn` plumbing is U48 work.
4. **Q4 — reset semantics.** Taken as recommended: per-instance
   machine reset preserves the emulated timeline and RTC value and
   must not reload host date (matches usual QEMU device reset:
   `hw/rtc/mc146818rtc.c:987-1013`, `hw/rtc/pl031.c:190-204`); a
   composition run starts at `epoch + offset_s` at virtual time 0; a
   new composition run/restart or a reconnected peer re-applies
   `epoch + offset_s`; a link `MSG_RESET` notice does not rewind.
   Snapshot/migration is separate.
5. **Q5 — skew policy.** `skew_policy = report` default: in
   performance mode report only, and log at WARNING level (Python
   `logging`) when skew exceeds the configured `max_skew_ns` threshold;
   no abort or failure in performance mode. Lockstep invariant mismatch
   or late event still fails the run regardless of threshold.
6. **Q6 — lockstep start/absence.** Taken as proposed: all declared
   peers must send CLAIM within `claim_timeout_ms` before the first
   GRANT; timeout is fatal to the run; `claim_timeout_ms` is
   configurable with default 5,000 ms; no optional non-participating
   peer marker in v0 (a peer that should not participate is not
   declared).
7. **Q7 — icount under lockstep.** Taken as recommended: reject
   adaptive `shift=auto`; fixed `shift=N` and idle-warp integration or
   rejection remain for the U47 hook design (`qemu:U216`/`qemu:U222`,
   pending review).
8. **Q8 — wall-clock pacing of grants.** Not included in this slice
   (pure virtual-time lockstep); follow-up filed as `qemu:U223`
   (optional wall-clock pacing of coordinator grants, real-time mode),
   to revisit after U47/U49.
9. **Q9 — host-clock RTC option.** Accepted and explicitly
   selectable: maps to `-rtc clock=host` (`system/rtc.c:146`, `:165`);
   rationale: RTC-like clocks synchronized with host rather than
   ticking with emulation speed/cross-machine/CPU synchronization —
   this deliberately breaks the deterministic instruction-count↔time-tick
   relation but stays aligned with host communication. Emulated
   timeline remains the default; `rt` (host monotonic) is not exposed
   now.
10. **Q10 — U47 C virtual-clock hook interface.** Design delegated to
    heavy task `qemu:U222` (wave `qemu:W15`); `qemu:U216` remains the
    U47 prerequisite and no U47 code lands until that interface design
    is reviewed and accepted. The interface itself is not decided in
    this note.

## 12. U48 implementation record (RTC policy)

Store: `qemu:U48` · Wave: W20 · Branch `qemu/u48` on base
`11a7b4a58b`. This section records what landed against sections 5, 6
and 8 and where it diverges. Markers as above; **O** here cites the
U48 code.

### 12.1 Public spelling

- **O** `pyqemu.rtc.RTCPolicy(mode="emulated", epoch=None, offset_s=0)`
  (`pyqemu/rtc.py:137-186`), re-exported as `pyqemu.RTCPolicy` and
  `pyqemu.board.RTCPolicy`. An immutable value (`__slots__`, setattr
  refused, equality/hash on mode, epoch and offset); no module-global
  state, no extension import.
  - `mode`: `"emulated"` (default) or `"host"`; `rt` is not offered
    (Q9).
  - `epoch` (emulated only): `"YYYY-MM-DD"` or `"YYYY-MM-DDTHH:MM:SS"`
    UTC with an optional `Z`, an aware `datetime` with whole seconds, or
    signed int seconds from the Unix epoch. `None` captures
    `int(time.time())` once, when the policy is created
    (`epoch_source="captured"`; else `"configured"`).
  - `offset_s` (emulated only): signed int seconds, default 0.
  - Read-only reporting: `mode`, `epoch`, `epoch_source`, `offset_s`,
    `start` (`epoch + offset_s`), `start_datetime`, `argument` (the
    `-rtc` value), `qemu_args()` (`("-rtc", argument)`) and `report()`
    (all of them as a JSON object).
- **O** `Machine.local(..., rtc=policy)` and
  `Machine.spawn(..., rtc=policy)`; the default is a fresh
  `RTCPolicy()`, so every machine gets the emulated `clock=vm` RTC
  (`pyqemu/board.py:266-275`). `Machine.rtc` and
  `SpawnedMachine.rtc` return the policy;
  `SpawnedMachine.rtc_time(path="/machine", prop="rtc-time")` converts
  an existing QAPI `StructTm` property (the machine's `rtc-time` alias
  or an RTC's `date`) to an aware UTC datetime
  (`pyqemu/board.py:2104-2115`). A PL031 has no such property; its
  RTCDR is read over HMP `xp` instead.
- **O** Spawn plumbing: the coordinator resolves (by default, captures)
  the policy and sends its explicit epoch in the child's JSON config;
  the child rebuilds the same policy, launches QEMU with the identical
  `-rtc` argument and returns that argument in its ready report; a
  mismatch kills the child and raises `LaunchError`
  (`pyqemu/board.py:1985-1992`, `:2259-2260`).

```python
from pyqemu import RTCPolicy
from pyqemu.board import Machine

policy = RTCPolicy(epoch="2000-01-01", offset_s=3600)  # or RTCPolicy()
with Machine.spawn("arm", "boards.a:build", rtc=policy) as a, \
     Machine.spawn("arm", "boards.b:build", rtc=policy) as b:
    assert a.rtc.argument == "base=2000-01-01T01:00:00,clock=vm"
with Machine.spawn("arm", "boards.a:build", rtc=RTCPolicy("host")) as h:
    assert h.rtc.argument == "base=utc,clock=host"
```

### 12.2 Validation (all before any child is launched)

- TypeError: a non-str mode; a bool, float, bytes or other epoch type;
  a non-int or bool `offset_s`; an `rtc=` that is not an `RTCPolicy`
  (strings and dicts included).
- ValueError: an unknown mode (`rt`, `vm`, case variants); a string
  that is not one of the two ISO forms (QEMU's parser is laxer, with
  `%d` fields and calendar normalization, `system/rtc.c:111-139`; the
  policy refuses `2000-1-1`, `2000-02-30`, `utc`, `localtime`,
  fractional seconds and UTC offsets in strings); a naive or
  fractional-second datetime; a start outside years 1-9999
  (`MIN_START`..`MAX_START`, which Python can print and QEMU's
  `sscanf`/`mktimegm` takes); start `-1` (1969-12-31T23:59:59), which
  `mktimegm` returns like its error value so QEMU exits on it
  (`system/rtc.c:129-136`); and any `epoch` or non-zero `offset_s`
  with `mode="host"`.
- **P** Host mode refuses epoch/offset because QEMU turns
  `base=<datetime>,clock=host` into a per-process offset taken at each
  peer's own startup (`rtc_host_datetime_offset`,
  `system/rtc.c:60-63`, `:137`): that follows neither the host
  clock nor a shared timeline. Host mode always passes `base=utc`.
- Ranges a guest model cannot hold (the 32-bit PL031 wraps outside
  1970-2106) are not refused; that is a guest property.

### 12.3 Semantics as implemented

- Emulated: `-rtc base=<start>,clock=vm`; RTC = start + virtual seconds
  (`system/rtc.c:50-59`), so it stops with the VM.
- Reset: a machine reset (`Machine.reset`, QMP `system_reset`) does not
  touch the base; PL031 sets its tick offset only at init
  (`hw/rtc/pl031.c:190-204`). Verified on a running and on a stopped
  VM.
- Restart / reconnect: a new launch with the same policy object
  re-applies `start`; `argument` is a pure function of the immutable
  policy. There is no runtime rewind API, so a link `MSG_RESET` notice
  (`pyqemu/link/coordinator.py:206-208`, `:375-380`) cannot rewind the
  RTC; the link package is unchanged.
- Captured default: one capture per policy object; peers sharing the
  object share the explicit base; a spawn without `rtc=` is its own
  one-peer composition with its own capture.

### 12.4 Divergences from sections 5-6 and alternatives

- `RTCPolicy` is a standalone value, not yet a field of a `SyncPolicy`
  (U46/U47 own that object and can embed it as `SyncPolicy.rtc`).
- "Captured at composition start" is the policy's creation, not the
  first spawn: lazy capture at first use would make the policy mutable
  or need a shared mutable holder. Create the policy when the
  composition starts.
- The emulated default also applies to `Machine.local` (before U48 its
  RTC was QEMU's default `clock=host`), so local and spawned machines
  behave alike; no in-tree test depended on the host RTC.
- Alternatives considered and not taken: `rtc="emulated"`/dict
  shorthands (one typed value, no second spelling); capture per spawn
  (refused by Q3); `base=` with host mode (12.2); a status call now
  (left to the U46/U47 coordinator status call; this slice reports the
  policy, the child-confirmed argument and `rtc_time()`).
- `pyqemu.MachineProcess` (stock binaries) is not plumbed; append
  `policy.qemu_args()` to its arguments.
- No QEMU C, QMP, QOM or extension change was needed.

### 12.5 Left for later

- U46/U47: `SyncPolicy`, the status/reporting call (per-peer effective
  RTC, inter-peer RTC difference, `virtual_ns`), and RTC agreement at
  grant barriers.
- U38: wiring an actual reconnect to a respawn with the same policy.
- U49: measuring RTC agreement and host-mode jitter.

### 12.6 Verification

Build tree `/media/2TB/mouse/qemu/qemu-wt-u48-build` (the ASan+UBSan
arm-softmmu recipe of `qemu-build-and-test.md`, Python 3.14, pytest
9.2.0 installed in its `pyvenv`), 2026-12-18:

- `ninja pyqemu-arm-softmmu qemu-system-arm`: rc=0.
- `tests/pyqemu/test_rtc.py` (builds in `rtc_build.py`) under the
  ASan/UBSan environment: 10 passed (pytest), and meson test
  `pyqemu-rtc-arm-softmmu`: OK. Scenarios: policy forms, range and
  immutability; the validation cases; `rtc_time` conversion; no child
  launched for a bad `rtc=`; an emulated spawn at 2000-01-01 + 3600 s
  (advances, freezes with the VM, unchanged by `system_reset` on a
  running and a stopped VM, re-applied by a restart); one captured
  policy shared by two peers; the range-end bases launch; host mode
  within 3 s of host UTC, also with the VM stopped; `Machine.local`
  plus `Machine.reset` exactly at the start.
- Mutation check: with the `-rtc` argument dropped from
  `_validate_local`, the four emulated machine tests fail and the host
  test passes (QEMU's default is `clock=host`).
- `./run meson test --suite pyqemu`: 11 OK, 1 skipped (`pyqemu-link`:
  no protobuf runtime in the pyvenv).
- pytest `test_highlevel.py test_lowlevel.py test_peripheral.py
  test_isolation.py test_subprocess.py test_rtc.py`: 82 passed.

## Pitfalls

- Treating "cycles" as each peer's local core cycles instead of the
  composition reference frequency would let a core outrun another;
  grants are always equal ns.
- Adaptive icount (`shift=auto`) feeds host wall time back into
  virtual speed and conflicts with the coordinator as time master;
  idle warp can also advance virtual time without a grant.
- Starting peers with the QEMU default `-rtc clock=host` or a
  per-peer `base=utc` gives different epochs; emulated-timeline RTC
  needs a shared `base` and `clock=vm`.
- The 0 values in `Welcome.quantum_ns` and the coordinator clock are
  U37 placeholders, not behavior to depend on.
- `clock_step`/`clock_set` cannot be driven outside qtest
  (`system/qtest.c:727`, `:764`); a lockstep peer needs the U47 hook.
- WAITING must not block the main loop or hold the BQL; the peer must
  still serve port requests at its current instant (D4).
- Reconnect is a new session with no replay; resuming lockstep
  silently would break the barrier invariants.

## References

- `.agents/decisions.md` — D5 (`:156-165`), D6 R2 (`:167-193`), D1
  (`:128-142`), D4 (`:144-154`), D33 (`:524-534`).
- [`interconnect-protocol`](interconnect-protocol.md) — section 6
  time mechanism, section 10 failure semantics, section 14 work order.
- [`qemu-global-state`](qemu-global-state.md) — per-child virtual
  clocks.
- [`high-level-api`](high-level-api.md) — `Machine.spawn`,
  `SpawnedMachine.endpoint`, construction/lifecycle.
- QEMU docs: `docs/devel/tcg-icount.rst`, `docs/devel/replay.rst`,
  `docs/devel/clocks.rst`, `qemu-options.hx`.
- QEMU source: `include/qemu/timer.h`, `util/qemu-timer.c`,
  `system/qtest.c`, `system/cpu-timers.c`, `system/rtc.c`,
  `include/system/rtc.h`, `include/exec/icount.h`,
  `accel/tcg/icount-common.c`, `hw/rtc/mc146818rtc.c`,
  `hw/rtc/pl031.c`, `include/hw/core/clock.h`.
- Harness: `pyqemu/board.py`, `pyqemu/process.py`, `pyqemu/rtc.py`,
  `pyqemu/link/` (`coordinator.py`, `endpoint.py`, `peer.py`, `wire.py`,
  `link.proto`).
- Store prerequisites/follow-ups: `qemu:U46`, `qemu:U47`, `qemu:U48`,
  `qemu:U49`, `qemu:U216` (C virtual-clock hook), `qemu:U222` (U47
  hook interface design, wave `qemu:W15`), `qemu:U223` (optional
  wall-clock pacing, real-time mode).
