# Synchronization modes and RTC policy (D5)

Store: `qemu:U45` · Epic: E10 · Wave: W14 · Decisions: D5 (signed
2026-12-07; user direction 2026-12-17), D6 (R2 amendment), D1
(subprocess isolation), D4 (main-loop callbacks), D33 (protobuf
schema/codegen) · Input: `qemu:U36` link protocol · Status: design
note for user review; Q1-Q10 resolved by the user 2026-12-17
(section 11); U48 (RTC policy) implemented, recorded in section 12;
U47 (clock-synchronized mode) implemented, recorded in section 13
(D34-D36 signed 2026-12-18); D75 (multi-core icount shift) amended in
section 13.6 (signed 2026-12-24); U46 (performance mode) implemented,
recorded in section 14 (staged; its public spelling and observables,
14.1, approved as D37 on 2026-12-19); no U49 measurement yet.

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
(`.agents/knowledge/patterns/interconnect-protocol.md:249-254`,
`:343-358`). This note owns the *policy*: mode definitions, quantization,
CPU-frequency-aware pacing, RTC semantics, skew policy, reporting and
the measurement contract.

## 1. Constraints and current anchors

- **O** D1 isolates each machine in its own subprocess; there is no
  shared process state between instances (`.agents/decisions.md:128-142`).
  Each child has its own virtual clock (`timers_state`) and icount
  mode, so cross-instance time control is an IPC barrier
  (`.agents/knowledge/patterns/qemu-global-state.md:508-509`,
  `.agents/knowledge/patterns/interconnect-protocol.md:280-282`).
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
  (`pyqemu/link/link.proto:197`); and the bodies of Claim, Grant,
  Waiting and Clock (`pyqemu/link/link.proto:253-267`).
- **O** Historical (U37/U38, at base `fe39885590`, before U47): the
  schema was implemented but not the time mechanism: `time.lockstep`
  was not advertised and the time messages were dropped
  (`pyqemu/link/wire.py:110-111`, `pyqemu/link/peer.py:29-31`,
  `:372-373`); the coordinator's clock defaulted to 0
  (`pyqemu/link/coordinator.py:400`, `pyqemu/link/endpoint.py:112`) and
  `Welcome.quantum_ns` was hard-coded to 0
  (`pyqemu/link/coordinator.py:251`).  U47 replaced both in lockstep
  (section 13.3); without a lockstep policy they stay 0.
- **O** U38 (TCP/TLS, heartbeat interval/miss count, reconnect) is
  open. This note assumes only section 6 and section 10 of the
  interconnect note, not U38 implementation detail; heartbeat interval
  and miss count remain U38 link configuration
  (`.agents/knowledge/patterns/interconnect-protocol.md:356-358`).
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
  (`.agents/knowledge/patterns/interconnect-protocol.md:257-262`).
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
  (`.agents/knowledge/patterns/interconnect-protocol.md:263-272`:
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
  (`pyqemu/link/link.proto:255-257`), `Welcome.quantum_ns`
  (`:197`) and `Envelope.vtime_ns` (`:118-120`). QEMU exposes virtual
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
  (`pyqemu/board.py:1457-1460`, `:629-632`). A declared core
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
  master (`.agents/knowledge/patterns/interconnect-protocol.md:263-272`).
  For emulated-timeline RTC the coordinator owns the epoch and the
  virtual-time reference. The CLOCK heartbeat carries the sender's
  `vtime_ns` in the envelope (`pyqemu/link/link.proto:118-120`) and
  cumulative `events_late`, `max_lateness_ns`, `events_dropped`
  (`:263-267`). U46/U47 must supply real coordinator time and a real
  `Welcome.quantum_ns` in place of the 0 defaults of U37 (historical,
  at base `fe39885590`: `pyqemu/link/coordinator.py:251`, `:400`,
  `pyqemu/link/endpoint.py:112`); U47 does so in lockstep (13.3).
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
  - A per-instance machine reset (`Machine.reset`, `pyqemu/board.py:1764-1767`)
    resets device state; it must preserve the emulated timeline and
    the RTC value, and must not re-run host-date initialization or
    jump to host time. This matches QEMU device reset today
    (`hw/rtc/mc146818rtc.c:987-1013`, `hw/rtc/pl031.c:190-204`).
  - A composition run starts at `epoch + offset_s` when virtual time
    is 0.
  - A full composition restart or a new link session re-applies the
    epoch and offset. Reconnect is a new session with no state replay
    (`.agents/knowledge/patterns/interconnect-protocol.md:354`), so a
    reconnected peer restarts its guest/port state and re-applies the
    configured epoch.
  - The link `MSG_RESET` is a notice, not a command
    (`.agents/knowledge/patterns/interconnect-protocol.md:333-335`,
    `pyqemu/link/link.proto:269-271`). **Q** (resolved — section 11,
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
(`pyqemu/link/link.proto:263-267`); section 6 applies a late event at
the receiver's current time and counts it
(`.agents/knowledge/patterns/interconnect-protocol.md:257-262`).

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

Anchors when U45 was written (before U46-U48; numbers refreshed to the
U47 tree where the code is unchanged; U47's changes are section 13):

- **O** `Machine.spawn` accepts only a fixed option set (`datadir`,
  `ram_size`, `props`, `build_args`, `pythonpath`, timeouts;
  `pyqemu/board.py:177-179`, `:1882-1888`, `:1890-1893`), and its
  child builds the QEMU args in `_child_main` (`pyqemu/board.py:2562-2634`;
  since U47 also the link and the hook).
  `MachineProcess` takes arbitrary QEMU arguments
  (`pyqemu/process.py:655-662`) and exposes QMP `command`
  (`pyqemu/process.py:992`). `SpawnedMachine` is controlled through
  `.qmp()`; the D6 link is the caller's `Link`, addressed by
  `.peer_id` (`.endpoint` was retired by U316).
- **O** The link coordinator is already per-instance (no module-global
  state, `pyqemu/link/coordinator.py:108-109`), has a clock callable
  (`:1117`) and sends `Welcome.quantum_ns` (`:920-921`).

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
(`.agents/knowledge/patterns/interconnect-protocol.md:343-358`):

| Condition | Performance (advisory) | Clock-synchronized (lockstep) |
|---|---|---|
| link DOWN (no PONG/traffic in the heartbeat window) | port detached; run continues and reports it (`:353`) | fatal to the run; coordinator stops every peer (QMP or adapter) and reports failure (`:352`) |
| request deadline expires | requester raises local timeout; late response discarded/counted (`:347`) | same; a peer still serves port requests at its current instant (`:267-268`) |
| duplicate `seq` | frame discarded and counted (`:349`) | same |
| gap/reorder in `seq` or framing fault | link DOWN (`:350-351`) | link DOWN, fatal (`:350-351`, `:352`) |
| reconnect | new session: HELLO, new `seq` from 1, no state replay, ports restart from reset (`:354`) | not a silent resume; proposal: fail the lockstep run, require a new composition run / fresh claim (`:354`, `:352`) |
| declared peer absent / not attached | port requests get `ERR_CLOSED`; advisory run continues and reports (`:484-487`) | **P**: all declared peers must send CLAIM within `claim_timeout_ms` before the first GRANT; timeout is a fatal run abort (U47: deadline from the start of `run_until()`, D34, 13.1) |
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
  are not fixed here (`.agents/knowledge/patterns/interconnect-protocol.md:356-358`,
  `:656`, `:698`). The requirements above are policy constraints on U38/U47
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
    `pyqemu/link/link.proto:263-267`);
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
  (`pyqemu/board.py:280-288`). `Machine.rtc` and
  `SpawnedMachine.rtc` return the policy;
  `SpawnedMachine.rtc_time(path="/machine", prop="rtc-time")` converts
  an existing QAPI `StructTm` property (the machine's `rtc-time` alias
  or an RTC's `date`) to an aware UTC datetime
  (`pyqemu/board.py:2311-2322`). A PL031 has no such property; its
  RTCDR is read over HMP `xp` instead.
- **O** Spawn plumbing: the coordinator resolves (by default, captures)
  the policy and sends its explicit epoch in the child's JSON config;
  the child rebuilds the same policy, launches QEMU with the identical
  `-rtc` argument and returns that argument in its ready report; a
  mismatch kills the child and raises `LaunchError`
  (`pyqemu/board.py:2176-2183`, `:2625-2627`).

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
  (`pyqemu/link/coordinator.py:962-964`, `:1484-1489`) cannot rewind the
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

## 13. U47 implementation record (clock-synchronized mode)

Store: `qemu:U47` · Wave: W22 · Branch `qemu/u47` on base
`fe39885590`, worktree `qemu-wt-u47`, staged and not committed.  This
section records what landed against sections 2-7 and 9.1 and where it
diverges; the hook side (adapter, launch, tests) is also recorded in
[`virtual-clock-hook`](virtual-clock-hook.md) section 13.  **O** here
cites the U47 code by file and symbol.

### 13.1 Public spelling (approved: D36, 2026-12-18)

Names fixed by this note or by the hook note are used as written
(`SyncPolicy`, `mode`, `quantum_ns`, `quantum_cycles`, `reference_hz`,
`skew_policy`, `max_skew_ns`, `claim_timeout_ms`, `rtc`, `sync=`,
`time.lockstep`, and of the section 6 status names `mode`,
`barrier_active`, `quantum_ns`, `reference_hz`, `virtual_ns`,
`virtual_to_host_ratio`, `effective_hz`, `waiting`, `grants_received`,
`grant_ledger_ns`, `last_grant_seq`, `events_late`, `max_lateness_ns`,
`events_dropped`).  Everything else below is new; the user approved
the complete list as recorded here on 2026-12-18 (D36, option 1).

Module `pyqemu.sync` (new):

- `SyncPolicy(mode="clock_synchronized", *, quantum_ns=None,
  quantum_cycles=None, reference_hz=None, skew_policy="report",
  max_skew_ns=None, claim_timeout_ms=5000, rtc=None)`; read-only
  properties `mode`, `lockstep` (new), `quantum_ns`, `quantum_cycles`,
  `reference_hz`, `skew_policy`, `max_skew_ns`, `claim_timeout_ms`,
  `rtc`; methods `resolve(core_hz=())` (new) returning `{mode,
  quantum_ns, quantum_cycles, reference_hz, reference_source}` with
  `reference_source` one of `configured`, `peers`, `default`, and
  `report()` (new) returning `{mode, quantum_ns, quantum_cycles,
  reference_hz, skew_policy, max_skew_ns, claim_timeout_ms, rtc}`
  (`rtc` is `RTCPolicy.report()`).
- Functions `check_icount(value) -> int`,
  `icount_shift_for(hz, cores=1) -> int` (D75 adds `cores`),
  `cycles_to_ns(cycles, reference_hz) -> int`; constants
  `SYNC_MODES`, `SKEW_POLICIES`, `DEFAULT_QUANTUM_NS`,
  `DEFAULT_REFERENCE_HZ`, `DEFAULT_CLAIM_TIMEOUT_MS`,
  `QUANTUM_MIN_NS`, `QUANTUM_MAX_NS`, `MAX_ICOUNT_SHIFT` (all in
  `__all__`).  Re-exports: `pyqemu.SyncPolicy`,
  `pyqemu.board.SyncPolicy`.

`pyqemu.link`:

- `Coordinator(..., sync=None, time_limit_ns=None, on_fail=None)`;
  `Coordinator.sync` (attribute), `Coordinator.declare(peer_id,
  cpu_hz=None, cores=1)` (D75 adds `cores`),
  `Coordinator.run_until(target_ns, timeout=None)`,
  `Coordinator.time_status(history=False)`.
- `time_status()` keys (`host_ns` is section 6's
  `host_monotonic_ns`, measured from the first GRANT to the last
  completed barrier; per peer `grants` is the coordinator's count,
  `grants_received` the peer's): `mode`, `barrier_active`, `state`
  (`idle`, `claiming`, `running`, `held`, `failed`, `closed`),
  `failure`, `requested` {`quantum_ns`, `quantum_cycles`,
  `reference_hz`}, `quantum_ns`, `quantum_cycles`, `reference_hz`,
  `reference_source`, `claim_timeout_ms`, `time_limit_ns`,
  `virtual_ns`, `barrier_virtual_ns`, `rounds`, `barriers`,
  `partial_grants`, `host_ns`, `virtual_to_host_ratio`, `effective_hz`,
  `barrier_latency_ns` {`count`, `mean`, `p50`, `p95`, `max`},
  `skew_ns` {`max`, `peer_spread_max`, `peer_spread_mean`},
  `events_late`, `max_lateness_ns`, `events_dropped`, `rtc` {`mode`,
  `start`, `spread_s`}, `peers` {peer id: {`claimed`, `waiting`,
  `cpu_hz`, `cores`, `total_hz` (D75), `icount_shift`, `grants`,
  `last_grant_seq`,
  `grant_ledger_ns`, `base_vtime_ns`, `virtual_ns`, `elapsed_ns`,
  `skew_ns`, `max_skew_ns`, `mean_skew_ns`, `intermediate_waits`,
  `wait_host_ns`, `events_late`, `max_lateness_ns`, `events_dropped`,
  `rtc_s`, and with `history=True` `history` (a list of `(grants,
  vtime)`)}}, `others` {undeclared peer id: {`events_late`,
  `max_lateness_ns`, `events_dropped`}}.
- `LockstepError(LinkError)` with `.reason`.
- `PeerLink(..., vclock=None, on_down=None)`, `PeerLink.quantum_ns`
  (from WELCOME), `PeerLink.time_status()` (None without a vclock)
  with keys `claimed`, `quantum_ns`, `state`, `waiting`,
  `grants_received`, `grant_ledger_ns`, `grants_applied`,
  `applied_ledger_ns`, `virtual_ns`, `claim_vtime_ns`, `horizon_ns`,
  `wait_vtime_ns`, `waits`, `parks`, `shift`, `waiting_sent`,
  `clock_sent`, `events`, `events_late`, `max_lateness_ns`,
  `events_dropped`, `fail_reason`, `failure`.
- Behaviour visible on the wire: BYE reasons starting `lockstep:` (a
  peer's fault) and `lockstep run failed:` (the coordinator's); REFUSE
  `ERR_UNSUPPORTED` for a declared peer without `time.lockstep`;
  `stats` keys `time_dropped`, `waiting`, `clock`.

`pyqemu.board`:

- `Machine.spawn(..., sync=, link=, peer_id=, icount=)`,
  `Machine.local(..., icount=)`; `SpawnedMachine.sync`, `.icount`,
  `.peer_id`; the child's stderr line `pyqemu: lockstep link DOWN,
  stopping the machine: <reason>`.

Internal, not public: `wire.TIME_CAPS`, `wire.TIME_TYPES`,
`board._ChildLink`, `Machine._attach_vclock()`,
`Machine._release_vclock()`, the ready report's `icount_shift`.

Signed resolutions of the U47 review (user, 2026-12-18):

- **D34 — claim-gate anchor, option 2 (implemented).** The
  `claim_timeout_ms` deadline starts at the start of the first
  `Coordinator.run_until()` (the barrier loop), once.  Every declared
  peer must be claimed and WAITING within `claim_timeout_ms` from then;
  a declared peer that never attaches fails the run after the timeout
  (claim timeout: BYE to every participant, `on_fail`, `LockstepError`
  from `run_until`), so `run_until(timeout=None)` no longer waits for
  ever.  Declaring and spawning peers before `run_until()` consumes
  nothing; a peer claimed before it counts as claimed.  The timeout
  stays configurable (default 5,000 ms).  `run_until()` with no
  declared peer is a `LinkError` at once.  A free-running coordinator
  (`time_limit_ns=None`) that is never given a `run_until()` has no
  gate deadline.  Before D34 the clock started at the first CLAIM.
- **D35 — stop mechanism, option 1 (unchanged).** The coordinator
  stops participants by BYE; each lockstep child stops its own machine
  on link DOWN by sending itself SIGTERM (QEMU's shutdown request); the
  coordinator sends no QMP `quit`.
- **D36 — public spelling, option 1.** This section as recorded.

```python
from pyqemu import SyncPolicy
from pyqemu.board import Machine
from pyqemu.link import Coordinator, load_schema

load_schema('<build>')
coord = Coordinator(sync=SyncPolicy(quantum_ns=100_000),
                    time_limit_ns=0)
coord.declare('a', cpu_hz=100_000_000)     # shift 3
coord.declare('b', cpu_hz=800_000_000)     # shift 0
with Machine.spawn('arm', 'boards:a', link=coord, peer_id='a') as a, \
     Machine.spawn('arm', 'boards:b', link=coord, peer_id='b') as b:
    status = coord.run_until(20_000_000)   # 200 barriers
    coord.close()                          # ends the run cleanly
```

### 13.2 Policy and validation (sections 3, 4, 5.3, 7, 11)

- **O** `SyncPolicy` (`pyqemu/sync.py`) is immutable like `RTCPolicy`
  (`__slots__`, setattr refused, equality/hash over every field) and
  embeds `rtc` (default `RTCPolicy()`, captured at creation).  Q1: one
  of `quantum_ns`/`quantum_cycles`, default 1,000,000 ns, applied
  range 1,000..1,000,000,000 ns inclusive, ceiling conversion; Q2:
  `resolve(core_hz)` returns `reference_source` `configured`, `peers`
  (minimum declared core clock) or `default` (1 GHz, logged at WARNING
  when a cycle quantum uses it).  A cycle quantum without
  `reference_hz` is range-checked by `resolve`, which the coordinator
  runs at the first admission or spawn, before that peer launches.
- **O** Q5: `skew_policy` accepts only `"report"`; performance mode
  logs a WARNING when a peer's CLOCK `max_lateness_ns` exceeds
  `max_skew_ns`.  Q6: `claim_timeout_ms` default 5,000, configurable,
  fatal.
- **O** `Machine.spawn` checks before any launch (T7): lockstep needs
  `link=` with a `clock_synchronized` time master of the same policy, a
  `peer_id` declared with `Coordinator.declare`, an `rtc=` equal to the
  policy's (default: the policy's), and `-icount shift=N,sleep=off`.
  `check_icount` refuses a missing argument, `shift=auto` (also with
  `sleep=off`, which QEMU accepts: virtual-clock-hook.md section 11),
  `sleep=on` or no `sleep=off`, `align=on`, `rr=`/`rrfile=`/
  `rrsnapshot=`, unknown or repeated suboptions and a shift outside
  0..10, each with a `lockstep:` ValueError.  The default N is
  `round(log2(1e9 / (hz * cores)))` clamped to 0..10 from the peer's
  total rate (`Coordinator.declare(..., cores=1)`; D75) when a core
  clock was declared, else from the resolved reference frequency; an
  approximation for multi-core peers (13.6).

### 13.3 Time master (sections 2.2, 6, 7, 9.1)

- **O** `pyqemu/link/coordinator.py` `_TimeMaster`: the participants
  are the declared peers (`Coordinator.declare`; `connect` does not
  declare, so a plain port peer can share the composition).  Declared
  peers must negotiate `time.lockstep` (REFUSE `ERR_UNSUPPORTED`, run
  fails); undeclared peers are admitted and never claimed.  The time
  master's check runs before the peer is published for routing
  (`Coordinator._admit`, review fix).  An authenticated session of a
  declared, not yet attached participant that goes DOWN before its
  admission (HELLO passed, no PORTS) fails the run too; a second
  session refused `ERR_BUSY` while the participant is attached does
  not.  WELCOME
  carries the applied `quantum_ns` (0 without a lockstep policy); the
  coordinator clock in lockstep is the granted master time.
- **O** CLAIM after each participant's WELCOME; its first WAITING is
  the peer's base.  The claim gate passes when every participant is
  WAITING; its `claim_timeout_ms` deadline runs from the start of the
  first `run_until()` (D34) and its expiry fails the run.  Rounds
  grant equal `advance_ns` to all, the last one cut to a `run_until`
  target.
- **O** Ledger invariant: a WAITING must lie in `[base + L, base + L +
  2^shift)` for the total ledger `L` (shift from the spawn, else 1024
  ns); a WAITING at an earlier ledger boundary counts as an
  intermediate park; anything else fails the run.  A CLOCK with
  `max_lateness_ns` over `quantum_ns + 2^shift` fails it (late event).
- **O** Failure: a participant's DOWN (heartbeat, EOF, a BYE from a
  peer whose hook failed or that quit) or the gate timeout sends BYE to
  every participant (the peers stop their machines, 13.4), records
  `failure`, calls `on_fail(reason)` once and makes `run_until` raise
  `LockstepError`.  `Coordinator.close()` ends a run without failure.
- **O** `time_status()` reports section 6/9.1: mode, `barrier_active`,
  state, requested and applied quantum/cycles/reference_hz (+ source),
  `virtual_ns`, `barrier_virtual_ns`, `rounds`, `barriers`,
  `partial_grants`, `host_ns` (first grant to last barrier),
  `virtual_to_host_ratio`, `effective_hz`, barrier round-trip latency
  (count, mean, p50, p95, max), skew (max past the ledger, inter-peer
  spread max/mean), CLOCK counters, RTC (mode, start, spread of the
  peers' emulated RTC second), per peer grants, ledger, base, last
  WAITING, skew, host time WAITING for the others, counters, `cpu_hz`,
  `cores` and `total_hz` (D75: `hz * cores`, None without a declared
  clock), `icount_shift`, and an optional WAITING history.

### 13.4 Divergences from sections 2-9

- `connect()` does not declare participants: a test stub requester on
  a lockstep peer's port must not be claimed.  The participant set is
  `Coordinator.declare` only.
- `effective_hz` is reference cycles per host second
  (`virtual_to_host_ratio * reference_hz`); section 6 glossed it as
  "virtual ns/s", which is `virtual_to_host_ratio * 1e9` and is not a
  separate field.
- Barrier latency follows 9.1 literally (GRANT send to the last
  WAITING), so it includes the quantum's guest execution time.
- The claim gate's deadline starts at the first `run_until()` (D34),
  not at composition creation or the first CLAIM; spawns before it
  cost nothing (the spawn tests use the 5,000 ms default; the
  hand-built peers, launched while `run_until()` waits, use 60,000 ms
  under ASan).
- The coordinator stops peers by BYE; each lockstep child's link DOWN
  hook stops its own machine (SIGTERM to itself, QEMU's shutdown
  request), as section 7 allows ("QMP or adapter").  No QMP `quit` is
  sent by the coordinator, which holds no QMP handles (D35, signed).
- `Machine.spawn` freezes the composition only once every other option
  was checked; the child's ready report confirms the icount shift its
  hook read from QEMU, not the `-icount` text.
- Per-peer and coordinator CPU time, RSS and vCPU exits (9.1) are not
  collected; U49 measures them from outside.
- `skew_policy="fail"` (the section 5.3 proposal) is not accepted: Q5
  left no behaviour for it.

### 13.5 Verification and numbers (2026-12-18)

Build tree `qemu-wt-u47-build` (ASan+UBSan arm-softmmu, python
bindings + pxdgen, protobuf 7.37.0 and pytest 9.2.0 in its pyvenv):
`./run meson test --suite pyqemu --no-rebuild`: 15 OK, 0 skipped,
after D34 (the new `pyqemu-lockstep-arm-softmmu`: 20 of 20 scenarios
pass, `test_claim_gate_starts_at_run_until` included; no sanitizer
report in `meson-logs/testlog.txt`).  The skew/overhead numbers below
were measured before D34 (round 1), which did not change the barrier
loop.  The stored verify,
`test_two_instance_skew_overhead`: two spawned peers, both shift 3, a
busy counting loop, ASan build on this host (numbers are not U49
measurements):

| quantum | virtual | barriers | barrier latency p50 / p95 / max | lockstep pace | free pace | overhead | skew max / peer spread max |
|---|---|---|---|---|---|---|---|
| 100,000 ns | 20 ms | 200 | 0.48 / 1.37 / 4.3 ms | 0.16 virtual s/s | 3.40 | 95 % | 0 / 0 ns |
| 1,000,000 ns | 50 ms | 50 | 0.78 / 1.70 / 2.8 ms | 1.15 virtual s/s | 3.40 | 66 % | 0 / 0 ns |

GPIO across the link (T2, quantum 100,000 ns): 244 events, receive
minus send virtual time between -45,184 and +99,456 ns, all within one
quantum.  Commands and the rest of T1-T8 are in virtual-clock-hook.md
section 13.

### 13.6 Multi-core icount shift (D75 amendment, 2026-12-24)

D75 (signed) amends D5 and this section for SMP lockstep peers.  The
change is Python only: no C, QAPI, CLI, QOM or `link.proto` change and
no new dependency.  `Coordinator.declare(peer_id, cpu_hz, cores=1)`
(and `_TimeMaster.declare`) accepts the peer's core count, a positive
int (bool rejected); omitted `cores=` keeps an existing peer's count
and defaults to 1 for a new peer; default 1 preserves single-core
behaviour exactly.  The total peer rate is `cpu_hz * cores` and
`_TimeMaster.default_shift` computes the default fixed shift with
`icount_shift_for(hz, cores)`: `round(log2(1e9 / (hz * cores)))`
clamped to 0..10.  With icount one instruction on any vCPU advances
global virtual time by `2^N` ns, so each of N round-robin cores
averages `N * 2^N` ns per instruction (about `1/hz`).  For example, a
4-core 125 MHz peer shifts as 500 MHz: shift 1, 2 ns of global virtual
time per instruction, each core averaging 8 ns per instruction.

The shift is an **approximation**: icount is one global counter and RR
gives each of N vCPUs about 1/N of the virtual time; the fixed shift
assumes symmetric progress and picks the nearest power of two, off the
total rate by up to a factor sqrt(2) before clamping to 0..10 (for
example 4 x 800 MHz = 3.2 GHz clamps to shift 0).  A peer declaring
`cores=N` without `cpu_hz` has no total rate and keeps the resolved
`reference_hz` fallback; `cores` is then reported only.  `reference_hz`
derivation is unchanged (per-core minimum of the declared clocks).
`time_status` per-peer entries add `cores` and `total_hz`; existing
keys keep their spelling.

`Machine.spawn` passes the machine's effective CPU count (`cpus=`,
default 1) as `cores` to `default_shift` and records it at `launch`;
that effective count is authoritative for a spawned peer and supersedes
its declared `cores=`.  An explicit `icount=` still wins.  Adaptive
shift (D75 option 3) is not implemented here; to be filed.

## 14. U46 implementation record (performance mode)

Store: `qemu:U46` · Wave: W23 · Branch `qemu/u46` on base
`19ed6dad04`, worktree `qemu-wt-u46`, staged and not committed.
This section records what landed against sections 2.1, 5.3-5.4, 6, 7
and 9.1 and where it diverges.  Python only: no QEMU C, QAPI, CLI, QOM
or `link.proto` change, no new dependency; the lockstep code is
untouched (see F for the `others` counters a lockstep `time_status`
now shows for plain peers; `test_lockstep.py` passes unchanged but for
the one performance scenario, 14.6).  **O** cites the U46 code by file and
symbol.

### 14.1 Public spelling and observable changes (approved: D37, 2026-12-19)

Reused as approved (13.1/D36), no change of meaning:
`SyncPolicy("performance")`, `mode`, `reference_hz`, `max_skew_ns`,
`rtc`, `sync=`, `icount=`, `link=`, `peer_id=`, `time_status()` and its
composition keys, the per-peer keys `icount_shift`, `base_vtime_ns`,
`virtual_ns`, `elapsed_ns`, `virtual_to_host_ratio`, `effective_hz`,
`skew_ns`, `max_skew_ns`, `events_late`, `max_lateness_ns`,
`events_dropped`, `rtc_s`, and the U47 lockstep `others` key.

The user approved A-K as recorded here, with the three recommended
14.4 choices, as D37, option 1, on 2026-12-19 (as D36 did for U47).
Items A-D are new names; E-K change observable behaviour without a new
name.

- **A. Function** `pyqemu.sync.icount_pacing(value) -> dict` (in
  `pyqemu.sync.__all__`, not re-exported elsewhere), returning
  `{"pacing", "icount", "icount_shift"}` with `pacing` one of
  `"host"`, `"icount"`, `"icount_auto"` (three new value spellings).
  It is stricter than QEMU in one parse rule: a repeated suboption is
  refused, where QEMU keeps the last one.
- **B. Error prefix** `performance:` on the new performance-specific
  ValueErrors: every one of `icount_pacing`, the `Machine.spawn`
  refusal of `link=` to a coordinator without a policy, and
  `Coordinator(sync=performance, caps={... "time.lockstep" ...})`.
  The U47 spawn errors that also apply in performance mode (`sync=
  differs from the policy of the link coordinator`, `rtc= differs from
  the rtc of the sync policy`) stay unprefixed, as approved by D36.
- **C. WARNING texts** (logger `pyqemu.link.coordinator`):
  `performance: peer <id>: events up to <n> ns late, over max_skew_ns
  <m>` and `performance: the peers' virtual times are <n> ns apart,
  over max_skew_ns <m>`.
- **D. Performance-mode `time_status()` per-peer keys** `attached`,
  `down_reason`, `pacing`, `icount` (new), and `host_ns` (a U47
  composition key, now also per peer: the peer's window).
- **E. Frame stamps of a non-lockstep spawned child.**  Every frame
  such a child sends (HELLO, PORTS, PING, CLOCK, port requests and
  events, BYE) carries its `QEMU_CLOCK_VIRTUAL` in `vtime_ns` instead
  of 0 (`board._ChildLink._virtual_clock`), in performance mode and
  also for a spawn with a plain link (no policy).
- **F. Advisory CLOCK heartbeat on the wire.**  Every `PeerLink`
  without a vclock (U37/U38 peers included) sends one CLOCK in the
  same write as each heartbeat PING (`heartbeat_ms=0`: none).  A
  coordinator without a policy counts it in `stats['clock']` (no
  longer `stats['time_dropped']`); a lockstep coordinator reports an
  undeclared sender's counters under `time_status()["others"]` (the
  U47 key, now fed by every plain peer); a performance coordinator
  observes it.  An event stamped 0 (an unclocked sender) is counted but
  never timed as late, and a CLOCK stamped 0 gives no pace point.
- **G. Skew meaning in performance mode.**  `skew_ns` is measured
  between peers (each peer's lead over the slowest attached peer, from
  extrapolated virtual times), not peer versus coordinator as section
  6 sketched: the coordinator has no timeline in this mode.
- **H. WARNING rate limits.**  Lateness: when a peer's cumulative
  `max_lateness_ns` first exceeds `max_skew_ns`, then only each time
  it at least doubles (U47's performance branch warned on every CLOCK
  over the threshold).  Spread: once when it first exceeds the
  threshold, again only after it fell back to or below it.
- **I. Composition pace** in performance mode = the slowest *attached*
  peer's `virtual_to_host_ratio`/`effective_hz`; `host_ns` = the
  longest attached peer window (open alternatives in 14.4).
- **J. `Machine.spawn` refusals in performance mode**: `icount=` not
  accepted by `icount_pacing`, and `link=` to a `Coordinator` without
  a `sync=` policy (`performance: the link coordinator has no sync
  policy ...`); a repeated icount suboption is refused (QEMU keeps the
  last one).  `Coordinator(sync=performance)` refuses `caps=` with
  `time.lockstep`.
- **K. Pacing/RTC reporting scope.**  `pacing`, `icount`,
  `icount_shift` and `rtc_s` are reported only for the session
  `Machine.spawn` attached for its child (where it applied the
  policy's `-rtc`); every other session, also a later one of the same
  peer id, reports None.

Internal, not public: `coordinator._Observed`, `Session.launch`,
`_TimeMaster.register_pacing`/`_observe`/`_performance_status`,
`PeerLink._advisory_event`/`_ping`, `board._ChildLink._virtual_clock`,
`SpawnedMachine._pacing`, `sync._BOOL_WORDS`; the extension's private
`_virtual_clock_now()` lost its "test-only" docstring (now also the
performance child's link clock; no code change).

```python
from pyqemu import RTCPolicy, SyncPolicy
from pyqemu.board import Machine
from pyqemu.link import Coordinator, load_schema

load_schema('<build>')
policy = SyncPolicy('performance', max_skew_ns=1_000_000)  # rtc captured
coord = Coordinator(sync=policy, heartbeat_ms=100)
with Machine.spawn('arm', 'boards:a', link=coord, peer_id='a') as a, \
     Machine.spawn('arm', 'boards:b', link=coord, peer_id='b',
                   icount='shift=3,sleep=off') as b:
    ...                                   # both run, nobody waits
    st = coord.time_status()   # st['peers']['b']['pacing'] == 'icount'
```

### 14.2 Validation (before any launch)

- **O** `pyqemu/sync.py` `icount_pacing`: None is the host-paced
  default clock; otherwise a fixed `shift=N` (decimal 0..10,
  `sleep=on|off`, `align=on|off`) or `shift=auto` (`sleep=on`,
  `align=off`), with QEMU's option syntax: the implied first key
  (`-icount 3`), the bare `sleep`/`nosleep` flags
  (`util/qemu-option.c` get_opt_name_value) and the boolean words
  on/off/yes/no/true/false/y/n (`qapi_bool_parse`).  Refused with a
  `performance:` ValueError: no shift (QEMU then does not enable
  icount, so the report would lie), `shift=auto` with `sleep=off`
  (QEMU's own incompatibility, which its `icount_configure` misses
  because it tests the global before setting it,
  virtual-clock-hook.md section 11) or `align=on`, `align=on` with
  `sleep=off`, a sleep/align value outside QEMU's boolean words
  (on/off/yes/no/true/false/y/n), record/replay (`rr=`, `rrfile=`,
  `rrsnapshot=`: not a pacing source), unknown suboptions and repeated
  ones (QEMU keeps the last); TypeError for a non-str or empty value.
  The lockstep
  `check_icount` rule is not applied.
- **O** `pyqemu/board.py` `SpawnedMachine._check_sync`: a
  `performance` policy (given or the coordinator's) checks `icount=`
  with `icount_pacing`, keeps the U47 rule that `rtc=` must equal
  `policy.rtc` (default: the policy's), and refuses `link=` to a
  coordinator without a policy (`performance:`: its pace would not be
  observed); a different policy than the coordinator's was refused by
  U47 already.  Once every option passed and the child's session is
  attached (before the child starts), the pacing is recorded on that
  session (`register_pacing`), so a failed spawn or another session of
  the id never reports it (K).
- **O** `pyqemu/link/coordinator.py` `Coordinator.__init__`: a
  performance policy with `caps=` containing `time.lockstep` is a
  `performance:` ValueError (a vclock peer would otherwise wait for a
  CLAIM that never comes).  `declare()` and `run_until()` keep raising
  `LinkError` without a lockstep policy (U47 code, unchanged).
- `Machine.local(icount=)` is unchanged (passed through unchecked):
  a local machine has no policy and no barrier, and the U47 tests use
  it to launch hook peers with arguments the performance rule refuses
  (`shift=auto,sleep=off`, T7).

### 14.3 Semantics as implemented

- **No barrier.**  The coordinator offers no `time.lockstep`, WELCOMEs
  with quantum 0, sends no CLAIM or GRANT, receives no WAITING (a
  stray one is `time_dropped`), never fails a run and calls no
  `on_fail`.  Children are launched without the hook and without a
  forced `-icount`; each keeps its own pacing.
- **Advisory CLOCK heartbeat** (`pyqemu/link/peer.py` `PeerLink._ping`,
  `_advisory_event`): a peer without a vclock times every received
  GPIO/IRQ/STREAM event against its `clock` (an event stamped in its
  past is applied now and counted late, its lateness kept as a
  cumulative maximum; an event stamped 0, from an unclocked sender such
  as a plain `PeerLink` with the default clock, is counted but not
  timed; since U301/D46 the time is the application instant, which a
  pyqemu child reads under the BQL and also passes to `link_event`; a
  future-stamped event is applied on receipt, early, and not counted)
  and sends `CLOCK{events_late, max_lateness_ns,
  events_dropped}` stamped with its clock in the same transport write
  as each heartbeat PING, so it shares the PING's interval
  (`heartbeat_ms`, the coordinator's for spawned peers) and skip rule;
  `heartbeat_ms=0` sends none.  A performance child's link clock is
  its own `QEMU_CLOCK_VIRTUAL` (`board._ChildLink._virtual_clock`,
  read on the link threads without the BQL; 0 after `qemu_cleanup`,
  which `finish()` precedes), so its frames now carry real virtual
  time instead of 0 (also for a spawn with a plain link).
- **Observer** (`coordinator._TimeMaster._observe`): every admitted
  peer is observed (no declaration in performance mode); a new session
  of a peer id starts a new window.  Each CLOCK records
  `(monotonic receive time, envelope vtime_ns)` and the counters; a
  CLOCK stamped 0 updates the counters only (no pace point).
- **Pace window (stated):** per peer, from its session's first clocked
  CLOCK to its latest one.  `virtual_to_host_ratio` = virtual ns between
  those two CLOCKs / host ns between their receipts; `effective_hz` =
  ratio × `reference_hz` (the configured one, else 1 GHz with
  `reference_source="default"`), U47's definition (13.4).  Both are
  None before two clocked CLOCKs (never fabricated; also with
  `heartbeat_ms=0`).  The composition's ratio and `effective_hz` are
  the slowest *attached* peer's, its `host_ns` the longest attached
  peer window, so a detached peer's old window does not hold them.
  Accuracy: receive-time jitter over a window of `n` heartbeats; reports
  lag by up to one heartbeat.
- **Skew (report only, between peers, G):** at each CLOCK every
  attached observed peer's virtual time at that instant is estimated as
  its latest report moved on at its measured ratio (a peer without a
  ratio yet is left out, and reports `skew_ns` None); the spread
  (max − min) is accumulated (`skew_ns.peer_spread_max/mean`), and each
  peer's `skew_ns` is its lead over the slowest one (`max_skew_ns`
  its maximum).  Spawned peers start at different host instants, so
  the spread includes their launch offsets: it is instance skew,
  reported, not corrected.
- **WARNING (Q5, H):** with `max_skew_ns`, when a peer's cumulative
  `max_lateness_ns` first exceeds it and then each time it at least
  doubles (bounded by log2 of the lateness), and once when the spread
  first exceeds it (again only after it fell back to or below it).  No
  failure, no abort.  (Before U46 a performance coordinator warned on
  every CLOCK over the threshold; with periodic heartbeats that would
  repeat every interval.)
- **Link DOWN is advisory** (`_TimeMaster.down`): the peer is reported
  `attached=False` with its `down_reason`; its ports are detached by
  the U37 relay rules (requests to it: `ERR_CLOSED`); the others keep
  running and reporting; `state` stays `running`.  A performance
  child's DOWN does not stop its machine (U47 `_ChildLink._on_down`).
- **Pacing source per instance (K):** `pacing`, `icount`,
  `icount_shift` from `Machine.spawn`'s record on the child's session;
  None for any other session (a hand-built or foreign peer, or a later
  session of a spawned peer id).
- **RTC (5.4):** `SyncPolicy.rtc` is the default `rtc=` of every
  performance spawn, so peers of one policy share its explicit
  emulated base (captured once at policy creation, or configured);
  `RTCPolicy("host")` gives `base=utc,clock=host`.  Status `rtc`
  {`mode`, `start`, `spread_s`} and per peer `rtc_s = start +
  virtual_ns // 1e9` (each instance's own virtual clock, so the
  emulated RTCs drift with the skew and the spread shows it), only for
  sessions `Machine.spawn` launched with the policy's `-rtc` (K; a
  hand-built or foreign peer's RTC was never applied, so `rtc_s` is
  None and it is not in `spread_s`); host mode reports `start`/`rtc_s`
  None (the host clock, not observed).
- `Coordinator.time_status()` keeps U47's composition keys in
  performance mode with no barrier values: `barrier_active` False,
  `state` idle/running/closed, `failure` None, quantum keys,
  `time_limit_ns`, `virtual_ns`, `barrier_virtual_ns` None, `rounds`,
  `barriers`, `partial_grants` 0, empty `barrier_latency_ns`;
  `history=` has no effect (tested); `others` lists CLOCK senders that
  are not observed (none normally).  In lockstep, `others` now has the
  counters of every undeclared plain peer, which sends heartbeat
  CLOCKs (F; tested).  `PeerLink.time_status()` stays None
  without a vclock (U47 contract kept; the advisory counters reach the
  coordinator).

### 14.4 Divergences and alternatives

- Section 6 sketched `host_monotonic_ns`; U47 named it `host_ns`, which
  U46 reuses per peer.
- "`skew_ns` peer vs coordinator" (section 6): performance mode has no
  coordinator timeline (its frames are stamped 0), so skew is measured
  between peers.  Alternative not taken: a coordinator host-time
  reference (would compare virtual time with host time, i.e. the pace,
  already reported).
- **D37 — composition pace (decided).**  The slowest *attached*
  peer's.  Not taken: the mean, or no composition value (the per-peer
  values are the data).
- **D37 — heartbeat CLOCK by default (decided).**  On for every peer
  without a vclock (protocol section 6), no opt-in keyword (no new
  name); U37/U38 peers now send one CLOCK per PING (F).  Not taken: an
  opt-in `PeerLink` keyword (a new public name).
- **D37 — a 0 stamp means unclocked (decided)** (F): a real VM never
  reports 0 once it ran, but a peer whose clock legitimately starts at
  0 loses its very first point and events stamped exactly 0.  Not
  taken: a capability or per-peer flag for clocked senders (a wire
  change).
- `Machine.local(icount=)` unchanged (14.2).  A spawn with
  `sync=SyncPolicy("performance")` and no `link=` is allowed, checks
  `icount=` and applies the policy's RTC, but has no observer.
- Not done: per-peer CPU time/RSS (U49 from outside, as 13.4); a
  coordinator-side virtual clock; RTC application for peers that are
  not launched by `Machine.spawn` (hand-built or foreign peers pass
  their own `-rtc`); wall-clock pacing (U223).

### 14.5 Left for later

- U49: the measurement report from these keys (`virtual_to_host_ratio`,
  `effective_hz`, skew, counters, RTC spread), with the U49 workload.
- A spawn that fails after its session was attached keeps its launch
  record on that session.  If the child failed before PORTS, the
  session was never admitted and no status shows it; if it was admitted
  first, `time_status` keeps showing that observed session, detached
  (`attached` False, `down_reason`), with its `pacing`/`icount`/
  `rtc_s`, until a new session of the peer id replaces it.
- U38/E6: CLOCKs from foreign peers.  Python peripheral ports exist
  since U217 (D44; interconnect-protocol.md, U217 record): a spawned
  child serves its peripherals' `LINK_PORTS`, and their received events
  are counted for lateness by the child's `PeerLink` at the instant
  they are applied (U301, D46: applied on receipt, early ones not
  counted, `applied_ns` passed to `link_event`), Python
  GPIO inputs `qemu:U300`, line-level resync `qemu:U302`.

### 14.6 Verification and numbers (2026-12-18, review round 2026-12-19)

Build tree `qemu-wt-u46-build` (ASan+UBSan arm-softmmu, python
bindings + pxdgen; protobuf 7.37.0 via `meson compile
pyvenv_pyqemu_group`, pytest 9.2.0 installed in its pyvenv):
`ninja pyqemu-arm-softmmu qemu-system-arm` rc 0; `./run meson test
--suite pyqemu --no-rebuild` 16 OK (new `pyqemu-performance-arm-softmmu`;
76 PASS lines, no SKIP/FAIL and no sanitizer report in
`testlog.txt`); pytest `test_performance.py test_lockstep.py
test_rtc.py` 37 passed (the 7 performance scenarios also passed 3 of 3
further meson-style runs); `test_link.py` 43 and
`test_link_net.py` 60 tests OK.  `test_lockstep.py`'s
`test_performance_spawn` now expects the peer observed (`peers` has
`a` with `pacing="icount_auto"`, no WAITING).  After review, also covered:
`heartbeat_ms=0` (ratio None), a configured `reference_hz`, `history=`
no-op, a new session of a peer id (new window, no pacing/RTC record),
unclocked (0) stamps, the spread WARNING re-arming, a lockstep
coordinator's `others` for a plain peer, fixed icount pace equal to
the guest's instruction rate x 2^3 ns (within 15 %), and the
short-form icount flags.

`test_performance_three_instances`, three spawned peers running the
counting loop, heartbeat 100 ms, window first to latest CLOCK (about
4 s), ASan build on this host (not U49 numbers; four runs agreed
within 5 %):

| peer | pacing | `-icount` | virtual s per host s | `effective_hz` |
|---|---|---|---|---|
| host | `host` | none | 1.000 | 1.000 GHz |
| fixed | `icount` | `shift=3,sleep=off` | 4.55-4.65 | 4.55-4.65 GHz |
| auto | `icount_auto` | `shift=auto` | 0.95-0.99 | 0.95-0.99 GHz |

Guest progress over 3 s of host time: about 290 M loop iterations/s
under both icount pacings and 820-829 M/s on the host clock (no icount
instrumentation); every guest kept executing (no barrier).  Peer
spread max 15.6 s of virtual time (launch offsets plus the fixed
peer's 4.6x pace); RTC spread 15-16 s.  The killed `auto` peer was
reported `attached=False` with its DOWN reason while `host` and
`fixed` kept sending CLOCKs and stayed `running`, also after
`Coordinator.close()`.  Stub scenario (`test_stub_advisory`): paces
0.5 and 2.0 measured within 15 %, three late GPIO events (> 2 s late)
counted and warned, one spread WARNING, ERR_CLOSED to the detached
peer, no CLAIM/GRANT/WAITING.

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
- Without a `clock_synchronized` policy `Welcome.quantum_ns` and the
  coordinator clock stay 0; with one they are the applied quantum and
  the granted master time (U47).
- Performance-mode pace needs two CLOCKs per session: with
  `heartbeat_ms=0` (or before the second heartbeat) the ratio and
  `effective_hz` are None, not 0.
- Performance-mode peer spread includes the launch offsets of the
  peers; it is not a clock error to correct (14.3).
- A lockstep peer that quits fails the run; end a lockstep run with
  `Coordinator.close()` first, then close the machines.
- `clock_step`/`clock_set` cannot be driven outside qtest
  (`system/qtest.c:727`, `:764`); a lockstep peer needs the U47 hook.
- WAITING must not block the main loop or hold the BQL; the peer must
  still serve port requests at its current instant (D4).
- Reconnect is a new session with no replay; resuming lockstep
  silently would break the barrier invariants.

## References

- `.agents/decisions.md` — D5 (`:156-165`), D6 R2 (`:167-193`), D1
  (`:128-142`), D4 (`:144-154`), D33 (`:524-534`), D37
  (`:542-560`, U46 spelling, section 14).
- [`interconnect-protocol`](interconnect-protocol.md) — section 6
  time mechanism, section 10 failure semantics, section 14 work order.
- [`qemu-global-state`](qemu-global-state.md) — per-child virtual
  clocks.
- [`high-level-api`](high-level-api.md) — `Machine.spawn`,
  `SpawnedMachine.qmp()`, construction/lifecycle.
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
