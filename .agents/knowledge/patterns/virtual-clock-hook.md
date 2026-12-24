# Virtual-clock hook for lockstep grant boundaries (U47 prerequisite)

Store: `qemu:U222` (designs `qemu:U216`) · Epic: E10 · Wave: W15 ·
Decisions: D1 (subprocess isolation), D4 (main-loop callbacks), D5
(sync), D6 R2 (link protocol), D23 (shared core) · Inputs:
[`synchronization-design`](synchronization-design.md) (U45, Q10),
[`interconnect-protocol`](interconnect-protocol.md) section 6 · Status:
design approved by the user on 2026-12-17 ("U216 hook design is fine"),
including the recommended options of section 10; Q8 (a) confirmed on
2026-12-18. No C or Python code is written by this task; `qemu:U216`
and U47 implement against this note, with the section 10
recommendations as their baseline. `qemu:U216` is implemented
(section 12); U47 is implemented against it (section 13; staged; its
decisions D34-D36 signed 2026-12-18).

Markers used below:

- **O** — observed fact with a `path:line` citation.
- **P** — proposed default or work order for review; not signed, not
  implemented.
- **Q** — open choice the user must still review (section 10).

## When to use

Before writing `qemu:U216` (the C hook) and the U47
`clock_synchronized` mode that drives it. U45 owns the policy
(quantum, reference frequency, RTC, skew); U36/D6 owns the wire
mechanism (CLAIM, GRANT, WAITING). This note owns only the QEMU-side
mechanism: how one pyqemu child stops its virtual clock at a grant
boundary, advances by a granted `advance_ns`, waits on the main loop
and wakes on the next GRANT.

## 1. Requirement recap

- **O** The coordinator is the single time master. After CLAIM a peer
  advances virtual time only by `GRANT{advance_ns}`; grants are amounts
  and accumulate; a peer that used its grants stops in virtual time,
  sends `WAITING{vtime_ns}` and still serves port requests at the
  instant it stands at
  (`.agents/knowledge/patterns/interconnect-protocol.md:263-272`,
  `.agents/knowledge/patterns/synchronization-design.md:129-137`).
- **O** The wire bodies are `Claim {}`, `Grant { advance_ns }` and
  `Waiting { vtime_ns }` (`pyqemu/link/link.proto:253-261`).
  Historical (U37/U38, at base `fe39885590`): the link did not
  advertise `time.lockstep` and dropped the time messages
  (`pyqemu/link/wire.py:110-118`, `pyqemu/link/peer.py:29-31`,
  `:372-373`); U47 implements them (section 13).
- **O** U45 requires the hook to be per machine/process, not to hold
  the BQL while WAITING, to cover or disable icount idle warp, and to
  be reviewed before code
  (`.agents/knowledge/patterns/synchronization-design.md:548-572`,
  Q10 at `:761-765`).
- **O** In lockstep, skew is a correctness invariant: no peer may
  advance virtual time beyond its grant ledger
  (`.agents/knowledge/patterns/synchronization-design.md:422-428`,
  `:630-631`).

## 2. Observed constraints

### 2.1 qtest's clock commands are not usable by a running peer

- **O** `clock_step` and `clock_set` are parsed only when
  `qtest_enabled()` (`system/qtest.c:727`, `:764`) and call
  `qemu_clock_advance_virtual_time` (`system/qtest.c:744`, `:771`).
- **O** `qtest_enabled()` is `qtest_allowed`
  (`include/system/qtest.h:19-24`), which is the `allowed` flag of the
  qtest *accelerator* (`accel/qtest/qtest.c:52`). That accelerator runs
  dummy vCPU threads and keeps virtual time in its own counter
  (`accel/qtest/qtest.c:30-40`, `:67-70`): a qtest process executes no
  guest code. The qtest path is a test harness, not a run path.

### 2.2 `qemu_clock_advance_virtual_time` only works for qtest

- **O** It is documented for flows where time is delegated to an
  external source, moves only forward, and returns the new time
  (`include/qemu/timer.h:239-253`). It loops: compute the earliest
  virtual deadline, set the clock by `min(dest - clock, deadline)`,
  run `QEMU_CLOCK_VIRTUAL` timers of the main loop and the main
  AioContext, until the target is reached (`util/qemu-timer.c:701-720`).
- **O** "Set the clock" is `cpus_set_virtual_clock()`
  (`util/qemu-timer.c:665-668`), which does nothing unless the
  accelerator provides `set_virtual_clock` (`system/cpus.c:228-237`).
  Only qtest does (`accel/qtest/qtest.c:69-70`); TCG installs
  `get_virtual_clock = icount_get` under icount and no setter at all
  (`accel/tcg/tcg-accel-ops.c:212-216`).
- **O** Under TCG the clock read by the loop is host time without
  icount (`system/cpus.c:222-225`, `system/cpu-timers.c:86-101`) or the
  instruction counter with icount (`accel/tcg/icount-common.c:123-127`);
  neither moves because of the setter call above.
- **P** (inferred from the three items above) Calling it from the main
  loop under TCG would therefore spin with the BQL held until the
  clock moves on its own. The hook never calls it and never "sets" the
  virtual clock. Advancing by `advance_ns` means raising a *horizon* and
  letting the vCPU execute (or idle-warp) up to it.

### 2.3 What `QEMU_CLOCK_VIRTUAL` is under TCG

- **O** The virtual clock "only runs during the emulation"
  (`include/qemu/timer.h:28-31`); `qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL)`
  is `cpus_get_virtual_clock()` (`util/qemu-timer.c:650-657`), which is
  the accelerator's getter or else `cpu_get_clock()`
  (`system/cpus.c:208-226`).
- **O** Without icount, `cpu_get_clock()` is the host monotonic clock
  plus an offset while ticks are enabled (`system/cpu-timers.c:74-101`);
  ticks stop only through `cpu_disable_ticks()`
  (`system/cpu-timers.c:120-136`), which `do_vm_stop` calls
  (`system/runstate.c:436`). Execution is not bounded by virtual
  deadlines: virtual time is host-paced and a boundary can only be
  observed late.
- **O** With icount, virtual time is `qemu_icount_bias +
  (qemu_icount << shift)` (`accel/tcg/icount-common.c:123-127`,
  `:156-159`), read under the `vm_clock_seqlock`
  (`accel/tcg/icount-common.c:141-154`). The vCPU's instruction budget
  is limited to the next virtual-timer deadline
  (`accel/tcg/tcg-accel-ops-icount.c:37-67`), so a timer "will expire
  exactly when we exit the main run loop"
  (`docs/devel/tcg-icount.rst:35-49`). The budget is
  `icount_round(deadline)`, a ceiling division by `2^shift`
  (`accel/tcg/icount-common.c:225-229`,
  `accel/tcg/tcg-accel-ops-icount.c:63`).
- **O** icount is incompatible with MTTCG
  (`docs/devel/tcg-icount.rst:17-18`, `accel/tcg/tcg-all.c:128-132`,
  `:198-199`); under icount every vCPU runs in the single round-robin
  thread.
- **O** Under icount the main loop does not use the virtual clock for
  its own deadline (`util/qemu-timer.c:138-141`, `:687-698`); virtual
  timers run in the vCPU thread, from `icount_handle_deadline()` with
  the BQL held (`accel/tcg/tcg-accel-ops-rr.c:243-255`,
  `accel/tcg/tcg-accel-ops-icount.c:76-90`) or from a zero budget,
  which takes the BQL for them (`accel/tcg/tcg-accel-ops-icount.c:124-132`).

### 2.4 icount modes and idle warp

- **O** Fixed `shift=N` is precise mode; `shift=auto` is adaptive and
  rewrites the shift and bias against `QEMU_CLOCK_VIRTUAL_RT`
  (`include/exec/icount.h:12-23`, `accel/tcg/icount-common.c:169-208`,
  `:460-491`).
- **O** When every vCPU is idle the main loop calls
  `icount_start_warp_timer()` (`util/main-loop.c:632-637`). It returns
  early when the VM is not running or under qtest
  (`accel/tcg/icount-common.c:303-315`), takes the earliest deadline of
  the non-EXTERNAL virtual timers (`:334-343`), and then:
  - with `sleep=off`, adds exactly that deadline to the bias and
    notifies (`:353-367`) — virtual time jumps to the next timer;
  - with `sleep=on` (the default), arms a `QEMU_CLOCK_VIRTUAL_RT`
    timer (`:368-387`); when it fires, the bias grows by the *real*
    elapsed time (`:249-273`, `:256`), which can exceed the deadline by
    host latency.
- **O** With `sleep=off` and no armed timer, warp prints
  `warn_report_once("icount sleep disabled and no active timers")`
  (`accel/tcg/icount-common.c:338-342`).
- **O** `qemu-options.hx:5386-5387` documents that `sleep=off` cannot
  be combined with `shift=auto` or `align=on`, but `icount_configure`
  enforces only `align=on,sleep=off` from the parsed options
  (`accel/tcg/icount-common.c:433-436`). The `shift=auto` branch tests
  the *globals* `icount_align_option` and `icount_sleep`
  (`accel/tcg/icount-common.c:444-450`) before they are assigned from
  the options (`:452`, `:458`); `icount_sleep` defaults to true
  (`:47`). So `-icount shift=auto,sleep=off` (and `shift=auto,align=on`)
  is accepted. See the finding in section 11. pyqemu therefore cannot
  rely on QEMU to refuse these combinations.

### 2.5 Stopping vCPUs, run state and the main loop

- **O** `pause_all_vcpus()` disables `QEMU_CLOCK_VIRTUAL`, sets
  `cpu->stop` on every vCPU and waits on `qemu_pause_cond` with the BQL
  released until all are stopped (`system/cpus.c:586-611`);
  `resume_all_vcpus()` returns early unless the run state is running,
  re-enables the clock and resumes (`system/cpus.c:613-625`).
- **O** A disabled clock reports no deadline and runs no timers
  (`util/qemu-timer.c:223-225`, `:261-263`, `:531-533`), and
  `qemu_clock_enable(type, false)` must not be called from a callback
  of a timer on that clock (it waits for the timer list: deadlock)
  (`util/qemu-timer.c:152-171`).
- **O** A stopped vCPU counts as idle (`system/cpus.c:72-75`,
  `:82-97`); a vCPU with `stop` pending or queued work does not
  (`:84-86`). `cpu_can_run()` is false for both
  (`system/cpus.c:274-283`).
- **O** `pause_all_vcpus()` does not keep the virtual clock disabled
  under icount; the round-robin thread re-enables it:
  - `timer_mod_ns()` notifies the timer list when the timer becomes
    the earliest (`util/qemu-timer.c:460-471`, `:291-298`); the main
    loop's notify callback is `qemu_timer_notify_cb`
    (`util/main-loop.c:198`), which, for the virtual clock under icount
    and off the vCPU thread, queues `async_run_on_cpu(first_cpu,
    do_nothing)` (`system/cpu-timers.c:240-263`). Queuing work does
    `cpu_exit()`, which kicks (`cpu-common.c:133-142`,
    `hw/core/cpu-common.c:77-82`).
  - Queued work makes the vCPU non-idle, so `rr_wait_io_event()`
    returns and runs the work (`accel/tcg/tcg-accel-ops-rr.c:109-125`).
    The inner loop is then entered (`:263`) and calls
    `qemu_clock_enable(QEMU_CLOCK_VIRTUAL, true)` (`:276-277`)
    *before* testing `cpu_can_run()` (`:279`), even for a stopped vCPU.
  - With the clock enabled again and the vCPUs idle, a timer due now
    gives warp a deadline of 0, which notifies the virtual clock
    (`accel/tcg/icount-common.c:388-389`) and repeats the wake; the
    next pass of the loop runs due timers from `icount_handle_deadline()`
    (`accel/tcg/tcg-accel-ops-icount.c:87-88`).
  So any `timer_mod` on a virtual timer while parked, including a
  boundary re-arm or a device timer armed by port service, and any
  other work queued on a vCPU, re-enables the clock.
  *Correction (U216, 2026-12-18; see 12.4):* this overstates it. The
  kick sets `exit_request` (`accel/tcg/cpu-exec.c:762-774`) and the
  inner loop breaks on it (`accel/tcg/tcg-accel-ops-rr.c:271`) before
  the re-enable, so while parked the re-enable is a race (the
  loop-top clear at `:225` must wipe the request first). It was seen
  only in the PARKING window. Window 4 of 3.4 is therefore a race, not
  a certainty; the guard's third site still closes it. Virtual timers
  due at the current instant then run while the vCPUs are paused, and
  with `sleep=off` warp can advance to the next device timer. If a
  timer is due now and nothing removes it, the main loop and the vCPU
  thread spin.
- **O** `vm_stop()` from a vCPU thread only queues a request and stops
  the current vCPU (`system/runstate.c:467-479`); on the main thread
  `do_vm_stop` changes the run state, disables ticks, pauses vCPUs,
  emits the QMP STOP event and drains/flushes all block devices
  (`system/runstate.c:428-452`).
- **O** Other main-loop paths resume vCPUs directly: the reset request
  path (`system/runstate.c:1045-1049`), wakeup (`:1060-1065`) and
  `vm_start()` (`:527-531`).
- **O** `qemu_main_loop()` alternates `main_loop_should_exit()` and
  `main_loop_wait()` (`system/runstate.c:1077-1086`). The wait releases
  the BQL around `qemu_poll_ns()` (`util/main-loop.c:331-346`).
  Bottom halves are "wait-free, thread-safe and signal-safe" to
  schedule (`include/qemu/main-loop.h:64-67`,
  `include/qemu/aio.h:478-489`).
- **O** `docs/devel/multiple-iothreads.rst:36-42` ties the main loop to
  the BQL; legacy `timer_new_*()` timers live on the main loop and need
  the BQL (`docs/devel/multiple-iothreads.rst:65-75`).
- **O** Replay: virtual-clock timers are deterministic under icount,
  `QEMU_CLOCK_VIRTUAL_RT` (warp) is not and must be logged
  (`docs/devel/replay.rst:135-145`).

### 2.6 Process model and the harness

- **O** D1: one machine per Python subprocess
  (`.agents/decisions.md:128-142`); each child has its own
  `timers_state` and icount mode
  (`.agents/knowledge/patterns/qemu-global-state.md:508-509`).
  `timers_state` is a single process-global struct
  (`include/system/cpu-timers-internal.h:30-64`,
  `system/cpu-timers.c:267`).
- **O** D4: Python callbacks run on the main loop; no Python exception
  crosses a C callback (`.agents/decisions.md:144-154`).
- **O** `_run_main_loop()` calls `vm_start()`, releases the GIL by hand
  around `qemu_main_loop()`, then stops the VM in run state shutdown;
  lock order is BQL then GIL (`pyqemu/qemu/_qemu.pyx:1689-1726`,
  `:1711-1720`). Only `_VClock.post_grant()` (U216) releases it too
  (`pyqemu/qemu/_qemu.pyx:77-80`). The spawned child builds its QEMU
  arguments in `_child_main` and runs `Machine.run()`
  (`pyqemu/board.py:2562-2634`, `:1776-1789`); the parent controls it
  through `SpawnedMachine.qmp()`, and link data goes through the
  caller's `Link` by `.peer_id`.
- **O** A link session reads frames on its own Python thread
  (`pyqemu/link/endpoint.py:131-132`, `:241-283`); port handlers run on
  that thread (`pyqemu/link/peer.py:23-27`). Main-loop integration of
  G3 port service is E6/U37 work
  (`.agents/knowledge/patterns/interconnect-protocol.md:323-325`).
- **O** The fork's private C lives in the shared core next to the
  `pyqemu-board` machine, whose per-machine state hangs off the
  machine object (`pyqemu/qemu/pyqemu-board.h:1-9`,
  `pyqemu/qemu/pyqemu-board.c:37-46`).

### 2.7 Finding that revises U45 section 3.4

U45 left open whether the first lockstep slice supports icount at all
(`.agents/knowledge/patterns/synchronization-design.md:247-252`). The
observations above point the other way: without icount the virtual
clock is host-paced and execution is not bounded by virtual deadlines
(2.3), so a grant boundary is only detected late. Without an added
clamp on the clock read (the Q1 host-paced alternative) the ledger
invariant cannot hold, and even with one the number of instructions
per quantum depends on host speed, so it is not deterministic. With
fixed-shift icount the boundary is an instruction-exact deadline.
**P** Lockstep *requires* fixed-shift icount in the first slice (Q1).

## 3. Proposed mechanism

### 3.1 Overview

- **P** A per-machine QOM object, `pyqemu-vclock` (fork-only, shared
  core), holds an absolute **horizon**: `horizon = vtime_at_claim +
  sum(advance_ns)`. The guest may execute, and idle time may warp,
  only up to the horizon.
- **P** A `QEMU_CLOCK_VIRTUAL` **boundary timer** (no
  `QEMU_TIMER_ATTR_EXTERNAL`, so warp sees it) is armed at the horizon.
  Under icount it caps the vCPU budget, so the vCPU stops at the
  boundary (2.3), and its callback starts parking.
- **P** Parking uses `pause_all_vcpus()` from a main-loop bottom half,
  without changing the run state: the run state stays `running`, no
  QMP STOP/RESUME event, no block drain (contrast 2.5 `do_vm_stop`).
- **P** A GRANT raises the horizon, re-arms the boundary timer and
  calls `resume_all_vcpus()` from a bottom half.
- **P** A core guard (Q3, three sites in `accel/tcg/`, section 3.4)
  clamps the icount budget and idle warp to the horizon, and keeps the
  round-robin thread from re-enabling the virtual clock while parked
  (2.5). Without it the clock is not guaranteed to stay disabled
  while WAITING (corrected by 12.4: in this tree the re-enable is a
  race, seen in the PARKING window, not a certainty).
  With it, no path can move virtual time past the ledger: not a missed
  timer, a foreign `resume_all_vcpus()`, warp racing the park, or a
  `timer_mod` while parked.
- **P** While WAITING the main loop runs normally with the BQL
  released in its poll (`util/main-loop.c:331-346`): QMP, link port
  service and timers on other clocks proceed. With the guard,
  `QEMU_CLOCK_VIRTUAL` stays disabled and stands at the WAITING
  instant.

### 3.2 State per machine/process

**P** One `PyqemuVclock` object per machine, a QOM child at a fixed
name, `/machine/pyqemu-vclock`, created only when the composition
selects `clock_synchronized`. It is a plain `Object`, not a device: it
models no hardware and must survive `system_reset` (U45 Q4: reset
preserves the timeline). Fields and locks:

| Field | Written | Read from other threads | Meaning |
|---|---|---|---|
| `state` | BQL + `snap_lock` | `snapshot()` | `DETACHED`, `RUNNING`, `PARKING`, `WAITING`, `FAILED` |
| `horizon_ns` | BQL + `snap_lock`; mirrored to the core guard | `snapshot()`; guard via `qatomic_read` | absolute virtual time limit; only increases while attached |
| `ledger_ns`, `grants` | BQL + `snap_lock` | `snapshot()` | sum of applied `advance_ns`, number of applied grants |
| `claim_vtime_ns`, `shift` | BQL + `snap_lock`, once at attach | `snapshot()` | virtual time at attach, icount shift |
| `wait_vtime_ns`, `wait_grants`, `waits` | BQL + `snap_lock` | `snapshot()` | last completed park: instant, grant count at that park, number of distinct parks |
| `fail_reason` | BQL + `snap_lock`, once | `snapshot()` | invariant, overflow or queue-full reason |
| `pending`, `closed`, `overflowed` | `pending_lock` | — | bounded FIFO of posted, unapplied `advance_ns` (proposed capacity 64); `closed` set by detach; `overflowed` set (sticky) by a `post_grant` that found the queue full |
| `boundary` | BQL | — | `QEMUTimer *` on `QEMU_CLOCK_VIRTUAL` |
| `apply_bh`, `park_bh` | scheduled from any thread; run on the main loop | — | grant application, park completion |
| `wake` | set on the main loop | Python reads the fd | "state changed" doorbell |

- **P** Every field returned by `snapshot()` is written only while
  holding `snap_lock` (a `QemuMutex`), and `snapshot()` reads them
  all under it, so the copy is consistent and race-free. Lock order:
  BQL, then `snap_lock` or `pending_lock`; the two inner locks are
  never nested and never held across a QEMU or Python call.
- **P** No new static or module-level mutable variable: everything
  above lives in the object. The only process-global state touched is
  QEMU's existing virtual clock (`timers_state`) plus one added field
  in it (Q3). That is acceptable under D1 because the virtual clock is
  already one per process (2.6).
- **P** A second attach in the same process is refused without a
  global: the machine already has a `pyqemu-vclock` child at the fixed
  name (and the guard field is not `INT64_MAX`).

### 3.3 State machine

| From | Event | Action (thread) | To |
|---|---|---|---|
| — | attach (before `vm_start`) | horizon = claim vtime = now; arm boundary at horizon; set guard (main, BQL) | `RUNNING` (parks at once on start) |
| `RUNNING` | boundary fires, now ≥ horizon | set `cpu->stop` on every vCPU, and `cpu_exit(current_cpu)` if in the vCPU thread; schedule `park_bh` (vCPU thread or main, BQL) | `PARKING` |
| `RUNNING` | boundary fires, now < horizon (grant raced in) | re-arm at horizon (BQL) | `RUNNING` |
| `PARKING` | boundary fires | nothing | `PARKING` |
| `WAITING` | boundary fires, every vCPU stopped | nothing; no re-arm (only reachable when something else re-enabled the clock; see the note below the table) | `WAITING` |
| `WAITING` | boundary fires, a vCPU not stopped (foreign resume: reset, wakeup, `cont`) | as from `RUNNING`, now ≥ horizon; the guard has kept the budget at zero | `PARKING` |
| `RUNNING` | `apply_bh` | raise horizon and guard; re-arm boundary (grants accumulate) | `RUNNING` |
| `PARKING` | `apply_bh` | raise the stored `horizon_ns` and re-arm the boundary, but leave the guard at the old horizon; nothing else (`park_bh` decides) | `PARKING` |
| `WAITING` | `apply_bh` | raise horizon and guard; re-arm boundary; `resume_all_vcpus()`; set `wake` | `RUNNING` |
| `PARKING` | `park_bh` | `pause_all_vcpus()`; if now < stored horizon (a grant came in during PARKING): set the guard to the stored horizon, then `resume_all_vcpus()`, go to `RUNNING` without WAITING; else complete the park (below) | `RUNNING` or `WAITING` |
| any other | `park_bh` | return at once (`park_bh` only runs in `PARKING`) | unchanged |
| any | `apply_bh` finds `overflowed` set, `advance_ns == 0` or a horizon overflow; or the invariant fails on a completed park | `pause_all_vcpus()` if running; record `fail_reason`; set `wake` (main, BQL) | `FAILED` |
| any | detach | see 3.6 | `DETACHED` |

- **P** The guard is raised only where vCPUs may run. During
  `PARKING` the vCPUs are stopped and count as idle
  (`system/cpus.c:87-88`). If the guard were raised already, a bottom
  half that drops the BQL before `park_bh` (for example inside
  `pause_all_vcpus()` elsewhere) could let `sleep=off` warp move
  virtual time toward the new horizon with no instruction executed.
  So `apply_bh` in `PARKING` stores the horizon, and `park_bh` copies
  it to the guard just before it resumes. In `RUNNING` and `WAITING`,
  `apply_bh` updates the guard before any resume.
- **P** Known gap, accepted: the `WAITING` "every vCPU stopped" row
  uses up the boundary without re-arming it. With the guard the clock
  stays disabled while parked, so the row is reachable only when
  something outside the hook re-enables the clock, such as gdbstub
  single-step (`gdbstub/system.c:603`), which is unsupported under
  lockstep (section 4, Q10). A later foreign resume would then find no
  boundary. The guard keeps its budget at zero, so the ledger still
  holds, but the vCPU thread spins until the next GRANT re-arms the
  boundary. Re-arming from a bottom half is rejected: with the clock
  left enabled by the outside caller, the timer would fire again at
  once and loop.

Park completion, only in `park_bh` with now ≥ horizon after
`pause_all_vcpus()`:

1. `wait_vtime = now`; check the invariant `horizon <= wait_vtime <
   horizon + 2^shift` (ceiling rounding of the last budget, 2.3; Q7).
   Horizons are absolute, so the rounding never accumulates.
2. Re-arm the boundary at the horizon. The clock is disabled, and the
   guard keeps it disabled (3.4), so the timer cannot fire until a
   resume; its only job is to catch a foreign resume.
3. If `(wait_vtime, grants)` differs from `(wait_vtime_ns,
   wait_grants)` of the previous completed park, store both and
   increment `waits`. A re-park after a foreign resume at the same
   instant and grant count leaves `waits` alone, so Python sends no
   duplicate WAITING.
4. Set `wake`.

- **P** Attach happens before `vm_start()` in `_run_main_loop`
  (`pyqemu/qemu/_qemu.pyx:1722`): the first resume hits a boundary due
  at once, so no instruction runs before the first GRANT (Q9). The
  resulting first park happens before the coordinator's CLAIM;
  section 6 says how the adapter holds that WAITING back.
- **Q** (resolved: Q8 (a), 2026-12-18) Same-instant ordering of
  virtual timers and port requests. With the guard, timers due
  exactly at the horizon run in the boundary's own timer pass before
  the park (list order, deterministic). Timers that port service
  arms at `wait_vtime` while WAITING are deferred to the next resume
  and fire before its first instruction, after every port request
  served at that instant.

### 3.4 Core guard (Q3)

The timer and the park alone leave these windows, each found in the
sources:

1. Between the boundary callback and `park_bh`, the vCPUs stop and
   count as idle (2.5) while the clock is still enabled and the
   boundary timer is no longer armed: with `sleep=off`, a main-loop
   iteration can warp to the next device timer beyond the horizon
   (`util/main-loop.c:632-637`, `accel/tcg/icount-common.c:353-367`).
2. A reset, wakeup or `vm_start()` in that window resumes vCPUs with
   no boundary armed (`system/runstate.c:1045-1049`, `:1060-1065`,
   `:527-531`); the budget is then the next device deadline.
3. The boundary timer cannot be re-armed inside its own callback at
   the current instant: the timer list loop would run it again at once
   (`util/qemu-timer.c:565`).
4. While parked, any `timer_mod` on a virtual timer or other queued
   vCPU work can make the round-robin thread re-enable the virtual
   clock (2.5; corrected by 12.4: the kick sets `exit_request` first,
   so this is a race, not a certainty). Then due timers run while
   WAITING, warp can jump past the
   horizon (`sleep=off`), and a timer due now spins the main loop and
   the vCPU thread through the deadline-0 notify
   (`accel/tcg/icount-common.c:388-389`,
   `accel/tcg/tcg-accel-ops-icount.c:87-88`).

- **P** (b, recommended) Add one field to `TimersState`,
  `int64_t time_horizon_ns`. `INT64_MAX` means off and is the default,
  so stock behaviour is unchanged. An accessor pair goes in
  `include/exec/icount.h`. Writes: main loop, BQL, `qatomic_set`;
  reads: `qatomic_read` from any thread. The horizon only increases
  while attached, so a stale read is conservative (a smaller budget),
  never an overshoot. Three sites read it:
  - `icount_get_limit()` (`accel/tcg/tcg-accel-ops-icount.c:37-67`):
    limit = `min(timer limit, icount_round(horizon - now))`, 0 at or
    past the horizon. After a foreign resume the vCPU executes zero
    instructions, runs the due boundary timer and re-parks (windows 2
    and the `WAITING` foreign-resume row of 3.3).
  - `icount_start_warp_timer()` (`accel/tcg/icount-common.c:334-391`):
    with a horizon set, return at once when `horizon - now <= 0`. That
    return comes *before* the `deadline < 0` warning (`:338-342`) and
    before the `deadline == 0` notify (`:388-389`). Otherwise deadline
    = `min(deadline, horizon - now)`, with "no timer" treated as
    `horizon - now`. Idle warp is then grant-driven: it can reach the
    horizon, never cross it (window 1).
  - The round-robin inner loop (`accel/tcg/tcg-accel-ops-rr.c:276-277`):
    with a horizon set, call `qemu_clock_enable(QEMU_CLOCK_VIRTUAL,
    ...)` only when `cpu_can_run(cpu)`. A stopped vCPU then leaves the
    clock as `pause_all_vcpus()` set it (window 4). Only
    `resume_all_vcpus()` re-enables it (`system/cpus.c:621`), and a
    grant or a foreign resume is exactly the moment to do so.
- **Q** (a) Zero change to `accel/tcg/` is not viable with the
  pause-based park. After the round-robin re-enable (window 4),
  `sleep=off` warp in WAITING jumps to the next device timer past the
  horizon unless a timer caps it. A 1 ns sentinel timer caps it, but
  each warp to the sentinel advances virtual time by 1 ns and the
  re-arm repeats, so the drift grows without bound. The only
  zero-core-change alternative is parking with `vm_stop` (Q2): the run
  state is not running, so warp returns at
  `accel/tcg/icount-common.c:303-305`. It pays the per-quantum costs
  of 2.5, and the round-robin re-enable still lets due timers run
  while parked, which leaves Q8 nondeterministic.

### 3.5 Invocation from the Python/link side

Options evaluated:

| Option | Shape | Assessment |
|---|---|---|
| (A) C entry points in the shared core, called from the extension | `pyqemu/qemu/pyqemu-vclock.{c,h}` beside `pyqemu-board`, hand-declared in `_qemu.pyx` | lowest latency; no public interface; per-machine object; fork-only. **Recommended** |
| (B) QMP command and event | e.g. `x-pyqemu-vclock-grant`, `X_PYQEMU_VCLOCK_WAITING` | a QAPI schema change (public interface, even with `x-`); JSON round trip per quantum; mixes time into the control channel, which D6 keeps for lifecycle (`.agents/knowledge/patterns/interconnect-protocol.md:327-335`). Only useful for stock `qemu-system-*` children; deferred (Q4) |
| (C) chardev link device in C | the deferred G1 C device speaking the link | needs protobuf in the C build; D33 scoped protobuf to Python. Rejected now; amended by D52 below |
| (D) qtest protocol | `clock_step` over a qtest chardev | impossible: needs the qtest accelerator, which runs no guest code (2.1) |
| (E) timer only | Python arms a QEMU timer and nothing else | cannot stop vCPUs or bound warp. Rejected |

Note (2026-12-23, user): the rejection above is the assessment as it
stood when U216 was designed. D52 amends D33's Python-only scope to
permit a build-time generated C codec from `link.proto` with no
protobuf runtime in the C build, behind the default-off
`--enable-pyqemu-link`/`CONFIG_PYQEMU_LINK` gate (D51-D56). That is
for E3, the fork C `netdev` `eth` endpoint (D49, D51-D56; U329 not
landed), not the vclock device; G1 itself remains deferred under
D21/D44. See `interconnect-protocol.md` section 8 and
`pyqemu-vswitch.md` section 12.

**P** Recommended C surface (names indicative; `vc` is a borrowed
pointer kept alive by a Python handle holding a QOM reference):

```c
/* Main thread, BQL, before vm_start(); one per process. */
PyqemuVclock *pyqemu_vclock_attach(MachineState *ms, Error **errp);
/* Any thread, no BQL, GIL released; false if detached or queue full. */
bool pyqemu_vclock_post_grant(PyqemuVclock *vc, uint64_t advance_ns,
                              Error **errp);
/* Any thread; copies every field under snap_lock. */
void pyqemu_vclock_snapshot(PyqemuVclock *vc, PyqemuVclockStatus *out);
/* Any thread: QEMU_CLOCK_VIRTUAL now (seqlock read; see lag below). */
int64_t pyqemu_vclock_now(PyqemuVclock *vc);
/* Read side of the wake EventNotifier; valid while vc is referenced. */
int pyqemu_vclock_wake_fd(PyqemuVclock *vc);
/* Main thread, BQL; idempotent. */
void pyqemu_vclock_detach(PyqemuVclock *vc);
```

- **P** Contract change, stated explicitly: today every extension
  call holds the GIL throughout, none releases it, and each checks the
  BQL rules (`pyqemu/qemu/_qemu.pyx:77-101`). `post_grant`,
  `snapshot`, `now` and `wake_fd` would be the first extension calls
  that run on a non-main thread without the BQL; `post_grant` also
  runs with the GIL released (`nogil`). U216/U47 must amend the
  module's GIL/BQL contract to name these calls and their thread-safety
  rule, rather than slip them in under the existing one.
- **P** Grant path: the link thread receives GRANT and calls
  `post_grant` with the GIL released. Under `pending_lock` it checks
  `closed` and the queue capacity, then either enqueues or, if the
  queue is full, sets the sticky `overflowed` flag and returns false.
  It unlocks and then schedules `apply_bh` in both cases. `post_grant`
  holds no BQL, so it never changes `state`. `apply_bh` sees
  `overflowed` under `pending_lock` and moves to `FAILED` under the
  BQL. A coordinator that outruns 64 unapplied grants is a protocol
  fault.
- **P** Grant arithmetic stays in `uint64_t`, with no signed
  overflow. While attached, `horizon_ns` is kept in `[0, INT64_MAX -
  1]`. `apply_bh` rejects `advance_ns == 0` and `advance_ns >
  (uint64_t)(INT64_MAX - 1) - (uint64_t)horizon_ns` before adding
  (the subtraction cannot wrap, given that range), and only then
  computes `horizon_ns += (int64_t)advance_ns`. No BQL is taken on the link
  thread, so the BQL→GIL order of `pyqemu/qemu/_qemu.pyx:1711-1720`
  cannot invert. `apply_bh` takes the BQL. If the state is `DETACHED`
  or `FAILED` it discards the queue; otherwise it drains the queue
  under `pending_lock` into a local list and applies the grants in
  arrival order.
- **P** WAITING path (Q5): the main loop sets the `wake` notifier; a
  Python thread of the peer's time adapter blocks on the fd, reads a
  snapshot and sends `WAITING{wait_vtime_ns}` once per new `waits`
  value. No Python runs on a QEMU thread for the hook, so no exception
  boundary or GIL acquisition is added to the main loop or the vCPU
  thread.
- **P** Stamping: `pyqemu_vclock_now` serves `Envelope.vtime_ns` and
  replaces the `lambda: 0` clock of the endpoint
  (`pyqemu/link/endpoint.py:112`). It reads the icount clock under the
  seqlock (`accel/tcg/icount-common.c:141-154`). Off the vCPU thread
  `current_cpu` is NULL, so in-flight instructions are not added
  (`:107-118`). While RUNNING the value therefore lags by up to the
  current budget (it moves at `icount_update`, `:98-105`), and a
  link-thread stamp is a lower bound. While WAITING it is exact.
  Events that originate in device code should be stamped on the vCPU
  or main-loop path with the BQL, not with this call.
- **P** Port service while WAITING: E6/U37 may choose either G3
  dispatch (link thread plus BQL hand-off, or a main-loop fd handler).
  Either way the hook guarantees the precondition: the BQL is free
  outside short bottom halves, the main loop polls, and
  `QEMU_CLOCK_VIRTUAL` reads `wait_vtime`, so responses carry
  `vtime_ns = wait_vtime`.

### 3.6 Ownership, lifetime, concurrency and RCU

- **P** The machine owns the object as a QOM child. Python holds one
  QOM reference through an `ObjectHandle`, following the extension's
  handle rule (`pyqemu/qemu/_qemu.pyx:34-51`). `Machine.close()`
  releases it, as it does the machine handle
  (`pyqemu/board.py:1793-1797`). Machines are never freed during the
  process (`pyqemu/qemu/pyqemu-board.h:26-29`), so `post_grant` from a
  link thread racing teardown hits a live object; after `detach` it
  returns false.
- **P** Teardown order:
  1. `detach` on the main thread with the BQL: set `closed` under
     `pending_lock`; set `DETACHED` under `snap_lock`; clear the guard
     (`INT64_MAX`); `timer_free` the boundary (the callback also runs
     with the BQL, 2.3, so the two serialize); set `wake`.
  2. The Python time thread wakes, sees `DETACHED` in its snapshot and
     exits; `Machine.close()` joins it.
  3. Python releases its handle. The notifier and bottom halves are
     freed only in the object's `finalize`
     (`include/qemu/aio.h:505-515`), which cannot run while the handle
     is held. The wake fd is therefore valid for as long as any Python
     thread can block on it, and Python never closes it.
  `Machine.close()` and the shutdown path call `detach` before
  `qemu_cleanup()`. Shutdown while WAITING needs nothing else, as
  `do_vm_stop` tolerates paused vCPUs (`system/runstate.c:436-439`).
- **P** Threads: the boundary callback may run in the vCPU thread
  (icount) or on the main thread. It only writes object fields under
  the BQL (and `snap_lock`), sets `cpu->stop`, kicks and schedules a
  bottom half. It never calls `pause_all_vcpus()` or
  `qemu_clock_enable()` (2.5). No lock is held across a call into
  Python.
- **P** RCU: the hook reads no RCU-protected structure and frees
  nothing through `call_rcu`; QOM refcounting, not RCU, governs the
  object. No `rcu_read_lock` section is added.
- **P** The hook adds no blocking call to the main loop. The one wait,
  inside `pause_all_vcpus()`, releases the BQL and lasts until the
  vCPU leaves its current translation block, the same wait `vm_stop`
  performs today.

## 4. icount interaction

- **P** `clock_synchronized` requires `-icount shift=N,sleep=off`
  with fixed `0 <= N <= 10` (Q1; U45 Q7,
  `.agents/knowledge/patterns/synchronization-design.md:745-748`).
  The launcher validates the arguments before spawning. `attach`
  re-checks `icount_enabled() == ICOUNT_PRECISE`
  (`include/exec/icount.h:19-27`) and the sleep mode; this needs a
  read accessor for `icount_sleep`, which is static today
  (`accel/tcg/icount-common.c:47`).
- **P** Choosing N: a fixed shift means `2^N` ns of virtual time per
  instruction (`qemu-options.hx:5367-5369`), a power-of-two
  approximation of the core speed. Each peer has its own N (its own
  icount mode, 2.6). Proposed default: `N = round(log2(1e9 /
  f_core))`, from the peer's declared CPU clock, clamped to 0..10 and
  reported; an explicit per-peer override wins. For example, 100 MHz
  gives 10 ns per instruction and N = 3 (8 ns); 800 MHz gives N = 0
  (1 ns). The resulting instruction rate can be off from the declared
  frequency by up to a factor of √2 (before clamping to 0..10). D75
  (signed 2026-12-24) extends this to multi-core peers:
  `Coordinator.declare(..., cores=N)` (default 1) and
  `Machine.spawn(cpus=N)` take the total peer rate `f_core * N` as the
  basis (`icount_shift_for(hz, cores)`). With one global icount, one
  instruction on any vCPU advances virtual time by `2^N` ns, so each of
  N round-robin cores averages `N * 2^N` ns per instruction (about
  `1/f_core`); it is an approximation because RR splits the virtual
  time across the N vCPUs and the power of two is rounded. Adaptive
  shift (D75 option 3) is to be filed, not in this slice. N is
  independent of U45's `reference_hz` (U45 section 4, Q2): grants are
  equal virtual ns for every peer, and `reference_hz` only converts
  `quantum_cycles` to ns
  (`.agents/knowledge/patterns/synchronization-design.md:269-283`).
- **P** `shift=auto` is rejected (U45 Q7). QEMU does *not* refuse
  `shift=auto,sleep=off` (2.4, section 11), so pyqemu rejects it
  itself at launch, and again at attach by checking `ICOUNT_PRECISE`.
- **P** `sleep=on` is rejected: its warp adds real elapsed time and can
  cross the boundary (2.4). With `sleep=off` and the guard, idle warp
  lands exactly on the next timer or the horizon, whichever comes
  first. Warp is then grant-driven and deterministic, and needs no
  separate ledger entry.
- **P** `align=on` and `rr=record|replay` are rejected in the first
  slice by pyqemu's own validation. Replay checkpoints around warp and
  timers (`accel/tcg/icount-common.c:307-332`) are not analysed here.
- **P** Single-threaded TCG follows from icount (2.3). SMP guests run
  round-robin. The budget is split across vCPUs
  (`accel/tcg/tcg-accel-ops-icount.c:92-103`), and the limit is
  recomputed every round, so the boundary stays exact. The extra cost
  for SMP guests is a U49 measurement.
- **Q** Still open: a host-paced (no icount) lockstep variant, which
  needs a clamp in `cpus_get_virtual_clock()` and a rewind of
  `cpu_clock_offset` at park; gdbstub single-step with
  `SSTEP_NOTIMER`, which toggles the virtual clock per vCPU
  (`accel/tcg/tcg-accel-ops-rr.c:276-277`, `gdbstub/system.c:603`) and
  is unsupported (not rejected) under lockstep. One consequence is the
  zero-budget spin gap recorded under 3.3.

## 5. Fork-only or upstream-shaped

- **P** The object, the C entry points and the Python adapter are
  fork-only, in the shared core beside `pyqemu-board`; they add no
  QEMU CLI option, QAPI command, event or run state.
- **P** The core guard (Q3(b)) is the only change to QEMU proper: one
  `TimersState` field, accessors in `include/exec/icount.h` (horizon,
  and a sleep-mode read) and three sites in `accel/tcg/`. It is
  written upstream-shaped: accelerator-neutral naming, a no-op when
  unset, no pyqemu symbol. It could therefore later become an upstream
  RFC. Any such submission is human-written under the upstream policy
  (`AGENTS.md`), not drafted from this note.
- **Q** Interfaces deliberately *not* chosen, for review: a QMP
  command/event (option B), a new `RunState` such as `sync-wait`
  (public QAPI change), and a `-icount` suboption or user-creatable
  `-object time-horizon` (public CLI). Each would make the hook
  reachable from stock binaries and is upstream-visible.

## 6. Python integration sketch (U47, not this task)

- **P** Launch: `_child_main` (`pyqemu/board.py:2562-2634`) appends the
  validated `-icount shift=N,sleep=off` and receives the link fd;
  attach happens in construction, before `run()`.
- **P** Peer side: a time adapter on `PeerLink` advertises
  `time.lockstep` and replaces the drop of U37 (historical, at base
  `fe39885590`: `pyqemu/link/peer.py:372-373`). Because attach before
  start parks the peer before any CLAIM (3.3), the adapter suppresses
  WAITING until it has received CLAIM. On CLAIM it sends one WAITING
  carrying the latest completed park (`claim_vtime` on a fresh start).
  After that it maps GRANT to `post_grant` and each new `waits` value
  to WAITING. The alternative, attaching only on CLAIM, is Q9.
- **P** Status for U45 section 6 and U49: `snapshot()` exposes
  `waiting`, `grants_received`, `grant_ledger_ns`, `virtual_ns` and
  the park count; the coordinator keeps the barrier latency.

## 7. Failure behaviour

- **P** These conditions set `FAILED`, always in `apply_bh` or
  `park_bh` with the BQL held: a failed invariant on a completed park;
  an overflowing horizon or `advance_ns == 0` (checked in unsigned
  arithmetic, 3.5); or a full grant queue, which `post_grant` records
  as `overflowed` under `pending_lock`. `FAILED`
  leaves the vCPUs paused and wakes Python, which reports to the
  coordinator. Per U45, a lockstep invariant failure fails the run
  (`.agents/knowledge/patterns/synchronization-design.md:422-428`).
- **P** Link DOWN while WAITING is handled by the coordinator (fatal,
  stop every peer:
  `.agents/knowledge/patterns/interconnect-protocol.md:352`); the hook
  needs no timeout of its own, and a WAITING peer stays responsive to
  the coordinator's QMP `quit`.
- **P** QMP `stop`/`cont` during lockstep stay legal: `stop` freezes
  the run state; `cont` resumes only up to the horizon (3.3). A user
  pause looks to the coordinator like a slow peer.

## 8. Test and verification strategy for U47

Tests live in `tests/pyqemu/` beside `test_link.py` and
`test_isolation.py`, use the U35 subprocess model and a small guest
(a counting loop, a virtual-clock timer device, a GPIO line across the
link). Commands follow
[`qemu-build-and-test`](../workflows/qemu-build-and-test.md).

| # | Test | Asserts |
|---|---|---|
| T1 | single peer, k quanta, busy loop (no idle) | each WAITING `vtime` satisfies the 3.3 invariant; `vtime` never exceeds the ledger; cumulative instructions `I_k` satisfy `I_k * 2^shift` within `[D_k, D_k + 2^shift)`, where `D_k = wait_vtime_k - claim_vtime` (per-quantum counts may differ by ±1 under ceiling rounding) |
| T2 | two peers, lockstep | GPIO events cross within one quantum. Determinism: with cross-link events delivered only while WAITING (or no cross traffic), two identical runs give identical WAITING sequences and cumulative instruction counts. With events applied mid-quantum, assert only the one-quantum bound, because the arrival instant depends on host timing |
| T3 | WAITING responsiveness and quiescence | with no GRANT, QMP `query-status` and a link MMIO read are answered within a bound; the response `vtime_ns == wait_vtime`; `vtime` and the raw icount are unchanged afterwards; a device timer armed at `wait_vtime` by the port request does not fire until the next GRANT (Q8 (a)); host CPU time of the child stays near idle (no spin, 2.5) |
| T4 | idle guest (WFI) | with no timer, and with a timer due past the horizon, the peer still reaches WAITING at exactly the horizon; the future timer does not fire early |
| T5 | foreign resume | QMP `system_reset`, `stop`/`cont` while WAITING execute zero instructions and re-park; `waits` unchanged, so no second WAITING is sent |
| T6 | grants during RUNNING and PARKING | grants accumulate; the boundary moves; a grant injected between the boundary callback and `park_bh` resumes without a WAITING and without a false `FAILED` |
| T7 | validation | `shift=auto` (also `shift=auto,sleep=off`, which QEMU accepts), `sleep=on`, `align=on`, `rr=...`, no icount and a second attach are refused with a lockstep-specific error before any run |
| T8 | failure and teardown | link DOWN while WAITING stops the run; shutdown while WAITING exits cleanly; `post_grant` after detach returns false; a full grant queue fails the run; the time thread exits and is joined before the handle is released |
| T9 | core guard unit | with the guard set: no boundary timer leaves budget and warp at the horizon; a `timer_mod` while paused does not re-enable the virtual clock or warp; with the guard unset, behaviour is unchanged (U216 C-level test) |

- **P** Sanitizers: run T1, T3, T5, T6 and T8 under an ASan/UBSan
  build of the extension (timer/BH/notifier leaks, use after detach).
  Run the cross-thread `post_grant`/`snapshot` paths under TSan once,
  as the hook adds the first non-BQL entries into the extension.
- **P** Stock behaviour: with the guard unset, an existing icount
  functional test (for example `tests/functional/*/test_replay.py`)
  and `make check-unit` must be unchanged; checkpatch on every C patch.
- **P** Overhead (park/resume per quantum, cost of single-threaded TCG)
  is U49's to measure, not a U47 pass criterion.

## 9. Work order

| Node | Scope |
|---|---|
| `qemu:U216` | the core guard, the `pyqemu-vclock` object and C surface, the extension contract amendment, T9, the C side of T1/T5/T6 |
| `qemu:U47` | launcher validation, Python adapter and `PeerLink` time support, coordinator grants, T1-T8, sanitizer runs |
| `qemu:U49` | barrier cost, park/resume cost, SMP round-robin cost |

## 10. Open choices for user review

**Approval (user, 2026-12-17).** The user accepted the design as
written ("U216 hook design is fine"). The recommended option of each of
Q1-Q10 below is the baseline for `qemu:U216` and U47. The alternatives
stay recorded for reference. Changing any choice needs a new user
decision.

1. **Q1 — icount requirement.** Recommended: lockstep requires
   `-icount shift=N,sleep=off`, fixed shift chosen per peer (section
   4), single-threaded TCG. This refines U45 Q7
   (`.agents/knowledge/patterns/synchronization-design.md:745-748`)
   and revises U45 section 3.4. Alternatives: also accept `sleep=on`
   with a grant-driven warp patch; a host-paced lockstep without
   icount (clock clamp plus offset rewind; holds the ledger but
   instructions per quantum are not deterministic).
2. **Q2 — parking primitive.** Recommended: `pause_all_vcpus()` /
   `resume_all_vcpus()` from bottom halves, run state stays
   `running`. Alternatives: `vm_stop`/`vm_start` per quantum (QMP
   STOP/RESUME events, block drain and flush each quantum, user-visible
   `paused`; the only zero-core-change option, 3.4); a new run state
   (public QAPI); a budget-only gate in the round-robin loop (lighter
   per quantum, more invasive in `accel/tcg/`).
3. **Q3 — core guard.** Recommended: (b) a `TimersState` horizon read
   at three sites in `accel/tcg/`: budget clamp, warp early return,
   and no clock re-enable for a vCPU that cannot run. It is a small
   core patch with a structural invariant. Alternative (a) without
   any `accel/tcg/` change is not viable with the pause-based park
   (sentinel drift, 3.4); it reduces to the `vm_stop` choice in Q2.
4. **Q4 — invocation channel.** Recommended: C entry points in the
   shared core (option A), with the extension's GIL/BQL contract
   amended for the non-BQL calls. Alternatives: QMP command/event
   (needed only for stock children; public interface); chardev C link
   device (needs C protobuf).
5. **Q5 — WAITING notification.** Recommended: `EventNotifier` fd plus
   snapshot, read by a Python thread. Alternative: a registered C
   callback that takes the GIL in the main-loop bottom half (D4-style,
   adds an exception boundary and a GIL wait on the main loop).
6. **Q6 — fork-only vs upstream.** Recommended: fork-only object and
   API, upstream-shaped core guard, no new CLI/QAPI surface.
   Alternative: design the guard as an upstream `-icount` suboption or
   QOM object now.
7. **Q7 — rounding tolerance.** Recommended: accept the ceiling
   rounding, `wait_vtime - horizon < 2^shift`, with absolute horizons.
   Alternatives: require quanta and grants to be multiples of
   `2^shift` (does not remove warp offsets); floor rounding with a warp
   top-up (stops early; risks a zero-budget livelock if the top-up is
   missed).
8. **Q8 — virtual timers at the WAITING instant.** Resolved: the user
   confirmed (a) on 2026-12-18. The clock stays disabled while parked;
   virtual timers due exactly at the horizon run in the boundary's
   timer pass before the park; timers that port service arms at
   `wait_vtime` fire on the next resume, after every port request
   served at that instant. `qemu:U216` implements it (section 12).
   (a, recommended with Q3(b)) Keep the clock disabled while parked.
   Timers due exactly at the horizon run in the boundary's timer pass
   before the park. Timers that port service arms at `wait_vtime` fire
   at the next resume, before the first instruction and after every
   port request served at that instant. This is deterministic given a
   deterministic request order. Cost: a device's reaction to a port
   request at the WAITING instant is only visible after the next
   GRANT.
   (b) Let them run while WAITING on the vCPU thread. The guard drops
   its third site, keeping the budget and warp clamps. Timers then
   interleave with port requests in host-timing order
   (nondeterministic), and the main loop and vCPU thread take extra
   wakeups (2.5).
   (c) Run due virtual timers explicitly on the main loop after each
   served port request, keeping the clock otherwise disabled. This is
   deterministic and immediate but needs more C: a timer pass with the
   clock enabled only for its duration.
9. **Q9 — attach timing.** Recommended: attach before `vm_start`, so
   no instruction runs before the first GRANT, with WAITING held back
   until CLAIM (section 6). Alternative: attach on CLAIM mid-run (the
   peer free-runs until claimed; horizon = vtime at claim).
10. **Q10 — unsupported combinations.** Recommended: reject
    `rr=record|replay`, `align=on` and `sleep=on`; document gdbstub
    single-step and savevm/migration as unsupported under lockstep.
    Alternative: reject gdbstub as well.

## 11. Finding: upstream `-icount` option validation

- **O** `icount_configure` documents and intends that `sleep=off`
  cannot be combined with `shift=auto` or `align=on`
  (`qemu-options.hx:5386-5387`). The `shift=auto` branch checks the
  previous values of the globals `icount_align_option` and
  `icount_sleep` instead of the parsed `align` and `sleep`
  (`accel/tcg/icount-common.c:444-450`). The globals are assigned only
  afterwards (`:452`, `:458`), and `icount_sleep` starts true (`:47`).
  So `-icount shift=auto,sleep=off` and `-icount shift=auto,align=on`
  are accepted, giving adaptive icount without sleep, or with align.
  The `align=on,sleep=off` check uses the parsed values and works
  (`:433-436`).
- **P** Classification: a CLI option-validation bug in TCG icount. It
  is not a security issue: TCG is the non-virtualization use case
  (`docs/system/security.rst:64-76`). pyqemu's validation does not
  depend on it (section 4).
- **P** Tracking: the main session may record this as a separate
  finding in the store. Any upstream report or patch is human-written
  under the upstream policy (`AGENTS.md`). This note does not draft
  one.

## 12. U216 implementation record

Implemented 2026-12-18 in worktree `qemu-wt-u216`, branch `qemu/u216`,
base `7c8bc0d34d`, against the approved baseline (Q1-Q10, Q8 (a)).
Staged, not committed.

### 12.1 Core guard (QEMU proper, upstream-shaped)

- `TimersState.time_horizon_ns` (`include/system/cpu-timers-internal.h`),
  statically initialised to `INT64_MAX` in `system/cpu-timers.c`;
  `icount_set_time_horizon()` (BQL, `qatomic_set`, asserts `>= 0`) and
  `icount_get_time_horizon()` (`qatomic_read`, any thread) live there
  and are declared in `include/exec/icount.h`.
- `include/exec/icount.h` also gains `icount_sleep_enabled()`
  (`accel/tcg/icount-common.c`; stub `false` in `stubs/icount.c`) and
  the pure inline `icount_clamp_to_horizon(deadline, now, horizon)`,
  shared by sites 1 and 2 and unit-tested.
- Site 1, `icount_get_limit()` (`accel/tcg/tcg-accel-ops-icount.c`):
  after the `INT32_MAX` cap, with a horizon set, the deadline is
  clamped to `horizon - icount_get()` (0 at or past it). Replay play
  mode is not touched (record/replay is rejected at attach).
- Site 2, `icount_start_warp_timer()` (`accel/tcg/icount-common.c`):
  with a horizon set, return when `now >= horizon` (before the
  no-timer warning and the deadline-0 notify); otherwise clamp, with
  "no timer" becoming `horizon - now`.
- Site 3, the round-robin inner loop (`accel/tcg/tcg-accel-ops-rr.c`):
  `qemu_clock_enable(QEMU_CLOCK_VIRTUAL, ...)` only when the horizon is
  unset or `cpu_can_run(cpu)`.
- No pyqemu symbol, no CLI/QAPI option. Without a horizon each site is
  one atomic read and the old code path.

### 12.2 `pyqemu-vclock` (fork-only, shared core)

`pyqemu/qemu/pyqemu-vclock.{c,h}`, linked into `libpyqemu-core.so`
beside `pyqemu-board` (`pyqemu/qemu/meson.build`). A plain `Object`,
QOM child `/machine/pyqemu-vclock`. State machine, locks (`snap_lock`,
`pending_lock`, leaf, never nested), boundary timer, `apply_bh`,
`park_bh`, `EventNotifier` wake, 64-entry FIFO with sticky overflow and
unsigned horizon arithmetic as in sections 3.2-3.6 and 7. No static
mutable state; the second attach is refused because the child exists
or the guard is set.

C surface (`pyqemu-vclock.h`): `pyqemu_vclock_attach(MachineState *,
Error **)`, `pyqemu_vclock_post_grant(vc, uint64_t, Error **)`,
`pyqemu_vclock_snapshot(vc, PyqemuVclockStatus *)`,
`pyqemu_vclock_now(vc)`, `pyqemu_vclock_wake_fd(vc)`,
`pyqemu_vclock_wake_clear(vc)`, `pyqemu_vclock_detach(vc)`; test-only
`pyqemu_vclock_test_hold_park(vc, bool)` and
`pyqemu_vclock_test_inject(vc, PYQEMU_VCLOCK_TEST_{RESUME,RESET,PROBE,
KICK,PAUSE}, Error **)`.

Attach checks: BQL, machine ready, run state `prelaunch` (Q9),
`ICOUNT_PRECISE`, `!icount_sleep_enabled()` (which also excludes
`align=on`: QEMU refuses `align=on,sleep=off`), `replay_mode ==
REPLAY_MODE_NONE`, no existing child, guard unset.

Extension (`pyqemu/qemu/_qemu.pyx`): `_vclock_attach(machine)` returns
a `_VClock` holding its own QOM reference; methods `post_grant()`
(GIL released), `snapshot()` (dict), `now()`, `wake_fd()`,
`wake_clear()`, `detach()`, `release()`, `_test_hold_park()`,
`_test_inject()`; constants `VCLOCK_STATES`, `VCLOCK_QUEUE`. Test-only
module functions `_icount_time_horizon()`, `_icount_set_time_horizon()`
and `_virtual_clock_now()`. The module docstring states the GIL/BQL
contract amendment (3.5): the first any-thread, no-BQL calls, and
`post_grant()` the only GIL-releasing one.

### 12.3 Additions and divergences from the indicative shape

- Added `pyqemu_vclock_wake_clear()`: clearing an `EventNotifier`
  portably (eventfd or pipe) is `event_notifier_test_and_clear()`;
  Python never reads the fd itself.
- `PyqemuVclockStatus` adds observational fields: `claim_icount`,
  `wait_icount` (raw icount at attach and at each distinct park, for
  T1), `parks` (every completed park, so a test sees a re-park that
  leaves `waits` unchanged), `guard_ns` (the core guard), the probe
  fields, and `fail_reason` as a fixed 160-byte buffer.
- `FAILED` hold (review fix, 2026-12-18). Section 3.3 has no row for
  a foreign resume after a failure. `vclock_fail()` pauses the vCPUs
  and re-arms the boundary at the horizon (`vclock_fail_hold()`), also
  when the failure came in PARKING or in `park_bh` (ceiling invariant),
  where the boundary had fired already. On a foreign resume the
  callback stops the vCPUs and schedules `park_bh`, which in `FAILED`
  pauses again and re-arms. The re-arm is never done inside the
  callback, where it would fire again at once. `fail_holds` in the
  status counts the holds. Without the re-arm a foreign resume after a
  failure left the vCPU at a zero budget with no boundary
  (`test_failures` times out).
- Stub: `stubs/icount.c` gains `icount_to_ns()` (abort, like
  `icount_get_raw()`) for builds without TCG. Attach calls it only
  after the `ICOUNT_PRECISE` check. GCC folds the call away even at
  `-O0` in a `--disable-tcg` build, so the missing stub did not show
  up there; it is needed for any compiler or flags that keep the
  reference.
- The snapshot's `guard_ns` is read under `snap_lock` but written by
  `icount_set_time_horizon()` under the BQL only. A snapshot can pair
  a new horizon with the previous guard for the length of one bottom
  half. It is diagnostic; the other fields form one consistent copy.
- `apply_bh` writes the ledger and the `WAITING -> RUNNING` state in
  one `snap_lock` section. With two sections a snapshot could show
  `waiting` with grants the park did not account for (found by the
  T1 test). In `RUNNING` it re-arms the boundary before raising the
  guard; both only increase, so the order is immaterial.
- `_VClock.release()` refuses while a `post_grant()` is in flight (a
  GIL-protected counter), so the object outlives every GIL-released
  call; the C contract says the caller keeps `vc` referenced.
- `detach()` leaves parked vCPUs paused; the object stays the
  machine's child (no re-attach).
- Test-only hooks (`hold_park`, `inject`) live in the object (no
  global) and are not part of the protocol; U47 must not use them.

### 12.4 Finding: section 2.5 overstates the parked re-enable

In this tree a TCG kick sets `exit_request`
(`accel/tcg/cpu-exec.c:762-774`, used by `rr_kick_vcpu_thread`,
`accel/tcg/tcg-accel-ops-rr.c:43-50`), and `queue_work_on_cpu()` calls
`cpu_exit()` (`cpu-common.c:133-142`). The inner loop tests
`exit_request` (`accel/tcg/tcg-accel-ops-rr.c:271`) *before* the clock
re-enable, so a wake-up of a stopped vCPU through these paths usually
breaks out without re-enabling. The re-enable happens when the loop-top
clear (`:225`) wipes the request first. Instrumented runs of the test
suite without site 3 saw it once per park in the PARKING window
(between the boundary and `park_bh`), and not while WAITING, even with
a burst of queued work and a foreign `pause_all_vcpus()`. So the
WAITING re-enable of 2.5 is a race, not a certainty. Site 3 stays:
with it the same runs logged 22 suppressed re-enables and none while
stopped. No design choice changes; the "fails before" evidence for
site 3 is the instrumentation, not an assertion test (12.5).

### 12.5 Tests and verification (2026-12-18)

Build tree `qemu-wt-u216-build`: ASan+UBSan arm-softmmu,
`python_bindings`+`pxdgen` (the section-"Local build trees" recipe of
`qemu-build-and-test.md`).

- T9 unit: `tests/unit/test-icount-horizon.c` (`icount_clamp_to_horizon`,
  unset/clamp/extremes); in `make check-unit` (114/114 OK).
- `tests/pyqemu/test_vclock.py`, meson `pyqemu-vclock-arm-softmmu`
  (suite `pyqemu`), each scenario a fresh child under
  `-icount shift=3,sleep=off`: `test_guard_budget`,
  `test_guard_unset_unchanged`, `test_guard_warp` (T9, guard without
  an object), `test_validation` (attach re-check: no icount,
  `sleep=on`, `shift=auto,sleep=off`, `align=on` (with the default
  `sleep=on`; QEMU refuses `align=on,sleep=off` itself),
  `rr=record`), `test_parks_at_each_horizon` (T1 C side; the
  back-to-back grants may coalesce or park at an intermediate
  horizon, and both are accepted), `test_idle_parks_at_horizon`
  (T4/T9), `test_timer_while_waiting` (T9, Q8 (a); child CPU time
  while parked < 0.25 s over 0.5 s), `test_foreign_resume` (T5:
  resume and reset), `test_grant_while_parking` (T6), `test_failures`
  (full queue, grant 0, horizon overflow; FAILED hold after two
  foreign resumes, no spin; detach/release).
- Not covered by a test: the `park_bh` ceiling-invariant failure. It
  needs a fault in the guard to trigger, and it shares
  `vclock_fail_hold()` with the tested failures.
- Without sites 1-3: `test_guard_budget`, `test_guard_warp`,
  `test_idle_parks_at_horizon` and `test_grant_while_parking` fail;
  with them all pass (5 repeated meson runs).
- `meson test --suite pyqemu`: 12 OK, 1 skip (`pyqemu-link`, no
  protobuf runtime).
- Stock icount: `tests/tcg` `arm-softmmu-memory` under
  `-icount shift=5,rr=record|replay` gives identical output with the
  ASan context-switch warning line filtered (the meson test diffs that
  PID-bearing line and fails under ASan for that reason only).
- Review round (2026-12-18): the `test_vclock.py` loop, the meson
  `pyqemu` suite and the no-TCG link are recorded in the U216 report.
  A private `--disable-tcg` x86_64 tree (`qemu-wt-u216-notcg-build`)
  links `pyqemu-x86_64-softmmu` at `-O2` and `-O0`, and its smoke test
  passes. Its `pyqemu-symbols-x86_64` check fails on the Xen symbol
  `xs_node_create`, unrelated to U216 and outside the tested pyqemu
  targets.
- Not run: TSan on the cross-thread paths, functional icount/replay
  tests (no asset cache), pytest (not in this venv); T2, T3 port
  service, T7 launcher validation and T8 link DOWN are U47's.

## 13. U47 implementation record

Implemented 2026-12-18 in worktree `qemu-wt-u47`, branch `qemu/u47`,
base `fe39885590`, staged and not committed.  Python only: no C, QAPI,
CLI or QOM change, no change to the U216 hook or the wire schema.  The
policy side (SyncPolicy, time master, public spelling, numbers) is
[`synchronization-design`](synchronization-design.md) section 13.

### 13.1 What landed (section 6 sketch)

- Launch (`pyqemu/board.py`): `Machine.spawn(..., link=, peer_id=,
  sync=, icount=)`.  `SpawnedMachine._check_sync` validates before any
  launch (T7, `pyqemu/sync.py` `check_icount`), derives `-icount
  shift=N,sleep=off` (section 4: N from the declared core clock, else
  the reference frequency; `icount=` overrides it) and registers the
  peer's shift with the time master.  The parent attaches one end of a
  socketpair to the coordinator; `_child_main` passes the other to
  `_ChildLink`, which attaches the hook with `Machine._attach_vclock()`
  after the construction and before `run()` (Q9), starts a `PeerLink`
  of kind `qemu` and reports the shift its hook read from QEMU (the
  parent compares it with the one it chose; the `-icount` text is only
  argv, and the attach re-check is the gate).  A session that goes
  DOWN between the handshake and the arming of the stop fails the
  launch (`LinkDown`, a setup `LaunchError` for `Machine.spawn`), so a
  child never reports ready on a lost link.  Teardown
  (`_ChildLink.finish`, main thread, BQL, after `run()`): detach (wakes
  and ends the time thread), BYE, join every link thread, then release
  the hook; `Machine._teardown` also detaches and releases a hook left
  by a failure path, before `qemu_cleanup()` (3.6).
- Peer adapter (`pyqemu/link/peer.py` `_TimeAdapter`, `PeerLink(...,
  vclock=)`): offers `time.lockstep` (and fails `start` unless WELCOME
  negotiates it), stamps frames with `vclock.now()`, holds WAITING back
  until CLAIM, answers CLAIM with one WAITING at the latest completed
  park (`claim_vtime` on a fresh start), posts each GRANT with
  `post_grant` (GIL released by the extension) and announces each new
  park `(wait_vtime, wait_grants)` from its time thread
  (`link-<id>-time`, polls the wake fd, `wake_clear` then `snapshot`)
  only when `wait_grants` equals the grants it posted, so a superseded
  park is never announced and a re-park after a foreign resume (same
  key) sends nothing.  Received port events are timed against
  `vclock.now()`; their lateness travels in a CLOCK sent before the next
  WAITING when the counters changed.  A GRANT before CLAIM, a GRANT of
  0, a refused `post_grant` or a `failed` hook state ends the session
  with a BYE that carries the reason.  `PeerLink.time_status()` exposes
  `waiting`, `grants_received`, `grant_ledger_ns`, `virtual_ns`,
  `waits`, `parks` and the rest of the snapshot (6).
- Stop on link DOWN: `_ChildLink`'s DOWN hook sends its own process
  SIGTERM (QEMU's termination handler requests the shutdown); without
  lockstep a DOWN only detaches.  The hook is armed only after the
  handshake, under a lock; `start()` checks for a DOWN that came
  before the arming (review fix, `test_t8_down_before_arm`).  It may
  still fire after `run()` returned and before `finish()` disarms it
  (under the same lock); that request reaches a QEMU that is still
  alive, as `finish()` comes before `Machine.close()` and its
  `qemu_cleanup()`, and is moot.  A WAITING peer therefore exits
  cleanly on the coordinator's BYE or on a lost link (7, T8).  The
  self-SIGTERM stop was kept by D35 (signed 2026-12-18; the
  coordinator holds no QMP handles, the extension exposes no shutdown
  request).
- Coordinator time master: synchronization-design.md 13.3.

### 13.2 Tests (`test_lockstep.py`, meson `pyqemu-lockstep-arm-softmmu`)

Helpers in `tests/pyqemu/lockstep_build.py` (A32 programs checked with
`llvm-mc -triple=armv7a`).  20 scenarios at U47 (19 + the D34 one);
22 since U250 (`test_t7_second_attach`, `test_stub_events_before_waiting`;
13.5); 24 since U301 (`test_u301_late_events_reported`,
`test_u301_event_while_waiting`):

| # | Scenario | Evidence |
|---|---|---|
| T1 | `test_t1_quanta`: spawned counting loop, shift 3, 6 quanta of 100,003 ns | each `D_k` in `[k*q, k*q + 8)`, `I_k * 8 == D_k` from r0/PC over HMP, history checked |
| T2 | `test_t2_determinism`: 100 MHz (shift 3) and 800 MHz (shift 0) peers, 10 quanta, two runs | identical WAITING sequences (relative to base) and registers; 8x instructions |
| T2 | `test_t2_gpio_across`: since U250 two spawned peers (13.5), a Python peripheral write toggles a `LINK_PORTS` GPIO, the sink echoes its receipt stamp | 244 events, none lost or dropped, stamps every 8,192 ns from base + 8,192, receive minus send in [-10,720, +99,456] ns, within q + 8 (U47 hand peers: [-45,184, +99,456]) |
| T3 | `test_t3_waiting_spawned` | `query-status` in about 1 ms, registers and WAITING count unchanged, child CPU < 0.25 s per s (0.00 measured) |
| T3 | `test_t3_link_read_while_waiting`: since U250 a spawned peer serving a `LINK_PORTS` MMIO port, a stub requester (13.5) | answered in 0.5-0.7 ms observed (the test bounds it at 2 s), `rsp.vtime_ns == wait_vtime`, registers unchanged; the nRF51 RNG timer the read arms at `wait_vtime` fires only on the next GRANT: the ISR interrupts the loop at the WAITING PC and r0 and reads CNTVCT two instructions later (U47: the test-only probe) |
| T4 | `test_t4_idle`: WFI guest, quantum 10 us, timer at 16 us | every WAITING exactly at base + ledger (0 ns skew), no warp warning |
| T5 | `test_t5_foreign_resume`: QMP `stop`/`cont`, `system_reset` while WAITING | no instruction (registers unchanged, then (0, 0) after the reset), no extra WAITING, the next quantum is exactly q/8 instructions |
| T6 | `test_t6_grants_running_parking`: hand peer against a scripted coordinator | a grant during a held PARKING raises the horizon, not the guard; resumes without a WAITING at h1; back-to-back grants accumulate; no failure |
| T7 | `test_check_icount`, `test_spawn_validation`, `test_t7_attach_refused`, `test_t7_second_attach` (U250; was part of the hand-built T3) | every refusal before a launch; `shift=auto,sleep=off` at the attach gives `lockstep: cannot attach ... fixed shift`; a second attach is refused |
| T8 | `test_t8_down_before_arm`: a BYE after WELCOME, delivered before the stop is armed | the launch fails with `LinkDown: lockstep: link DOWN before the run`; without the review fix the child reports ready and parks for good (60 s timeout) |
| T8 | `test_t8_link_down_and_shutdown`, `test_t8_full_queue`, every hand peer's teardown | killing one peer stops the other (BYE, SIGTERM, exit 0); quitting a peer fails a running run; closing the coordinator first is clean; 65 grants: the 65th refused, BYE with the reason; `post_grant` after detach False; time thread joined before release |
| D34 | `test_claim_gate_starts_at_run_until` | two spawns with 1.5 s pauses before `run_until()` under a 1,000 ms timeout pass; a declared, never-spawned peer fails `run_until()` after 1 s from its start and stops the spawned peer |
| — | `test_policy`, `test_stub_lockstep`, `test_stub_failures` (no QEMU) | Q1/Q2 rules; claim gate (D34: no deadline before `run_until()`, a never-attaching peer fails it after the timeout, nothing declared is refused), rounds, partial grant, ledger invariant, late event, DOWN, REFUSE of a declared plain peer, GRANT before CLAIM, a hook failing on its own, a declared peer DOWN before its admission, a vclock without the hook's methods (TypeError) |
| — | `test_performance_spawn` | a linked performance-mode peer is not claimed, keeps `shift=auto`, survives the coordinator's BYE |
| verify | `test_two_instance_skew_overhead` | synchronization-design.md 13.5 |
| U301 | `test_u301_late_events_reported`, `test_u301_event_while_waiting` (two spawned peers, D46) | b's reported `events_late`/`max_lateness_ns` equal those given by link_event's `applied_ns`; a BQL hold on b's busy side makes the application time differ from the lagging receipt clock (200 of 200 late, max 9,983,616 ns; the pre-U301 receipt counting reports a smaller maximum, 3 of 3 runs fail); an event received while WAITING is applied at `wait_vtime` and the RNG timer it arms fires only on the next GRANT (ISR at the WAITING PC, CNTVCT `wait_vtime + 16`) |
| U250 | `test_stub_events_before_waiting` (no QEMU): the real `_PortService` with stub hooks, a quantum run between the time thread's wake and its snapshot, a 0.3 s send | the event reaches b before its next GRANT (lateness exactly q); without `before_waiting` it is quanta late; a malformed operation and a dead service thread do not stall `flush()` |

Commands (build tree `qemu-wt-u47-build`, ASan+UBSan, protobuf 7.37.0):

Current (after D34, 2026-12-18):

- `ninja -C qemu-wt-u47-build pyqemu-arm-softmmu qemu-system-arm`: rc 0.
- `./run meson test --suite pyqemu --no-rebuild`: 15 OK, 0 skipped
  (lockstep, vclock, rtc, link, link-net, isolation, subprocess
  included); `pyqemu-lockstep-arm-softmmu` 20 of 20 scenarios (22 of
  22 since U250); no
  sanitizer report in `meson-logs/testlog.txt`.
- pytest `test_lockstep.py test_vclock.py test_rtc.py` under the
  ASan/UBSan environment: 40 passed.

Historical, not rerun after D34:

- `tests/pyqemu/test_lockstep.py --pkgdir <build>/pyqemu --gendir
  <build>` under the meson ASan/UBSan environment: round 1, 18 passed,
  5 sequential and 4 concurrent runs all 18/18; review round 2, 19
  passed in 3 more runs (see 13.4).  Earlier pytest: 38 (round 1), 39
  (round 2).
- TSan (`qemu-wt-u47-tsan-build`, `--enable-tsan`, GCC, glib not
  TSan-built, `LD_PRELOAD=libtsan.so`, `exitcode=0`): round 1, all 18
  scenarios pass, 84 reports in 24 processes (round 2: 19 pass, 85
  reports, same sites), none on the hook's own state:
  QEMU's lockless bottom-half list (`aio_bh_enqueue` vs `aio_bh_poll`,
  `util/async.c`, also reached from `pyqemu_vclock_post_grant` on the
  link thread and from the boundary callback), `iothread_run` vs
  `iothread_init` and the chardev mux at startup, plus one in the test
  process: `SocketTransport.close` vs a reader's `recv` on the same fd
  (U37 transport).

### 13.3 Divergences and gaps

- **G3 gap (U217), closed by U217/D44.** The link ports of a QEMU peer
  are served on the link threads, not on the main loop: since U217 a
  Python peripheral's `LINK_PORTS` are the spawned child's ports, and
  the reader thread hands a request or event to QEMU by taking the BQL
  itself (GIL released while it waits; `_peripheral_link_dispatch`,
  `_peripheral_link_call`), so a port request can act on a device
  register and raise IRQ outputs (interconnect-protocol.md, U217
  record).  What a peripheral sends is queued in its callback and sent
  by the child's service thread; an event recorded in a callback is
  stamped with the virtual time the wrapper reads under the BQL when
  the callback returns.  The
  U47 hand peers of T2 and T3 were replaced by spawned peers on the
  U217 service in U250 (13.5).  A received event is applied on receipt
  (U301, `qemu:D46`).  Its lateness is measured at the application
  instant, from the virtual time read under the BQL, which is also
  passed to `link_event` as `applied_ns`.  A future-stamped event is
  applied early and not counted; it is not held until its stamp.  An
  event received while WAITING is applied at `wait_vtime` before the
  next GRANT is posted (the reader thread serves frames in order), so a
  timer it arms fires on the next resume (Q8 (a));
  `test_u301_event_while_waiting` checks this on two spawned peers
  (interconnect-protocol.md, U301 record).
- The adapter reports a refused grant itself (BYE) instead of waiting
  for the hook's FAILED state: a grant refused before the main loop
  runs never reaches `apply_bh` when the stop comes first (T8).
- `_ChildLink` stops a lockstep machine with SIGTERM to itself (the
  extension exposes no shutdown request call); the child exits 0 and
  logs `pyqemu: lockstep link DOWN, stopping the machine: <reason>`.
- No test triggers the hook's `park_bh` ceiling-invariant failure
  (as 12.5).

### 13.4 Review round (2026-12-18)

- Blocker fixed: a link DOWN between `PeerLink.start()` and the arming
  of the stop was ignored, so the child reported ready and parked at
  the claim horizon for good.  `_ChildLink.start` now checks
  `peer.is_down` under the arming lock (DOWN sets it before it runs
  the hooks) and raises `LinkDown`; `test_t8_down_before_arm` fails
  without the check (child timeout after 60 s) and passes with it.
- Also changed: `Machine.spawn` freezes the time master's composition
  only after every other option passed; the ready report carries the
  hook's icount shift; the time master refuses before the peer is
  visible to routing; a declared peer DOWN before admission fails the
  run; a vclock is type-checked before use; the stop's comment and
  13.1 describe the post-run window correctly.
- Decided by the user on 2026-12-18 (synchronization-design.md 13.1):
  D34 option 2, the claim-gate deadline starts at `run_until()`
  (implemented: `_TimeMaster._start_gate`; `test_stub_failures` cases
  1-1c and `test_claim_gate_starts_at_run_until`); D35 option 1, the
  BYE + self-SIGTERM stop is kept; D36, the 13.1 spelling is approved.
- Round 2 (docs): every citation into `pyqemu/` and into these notes
  in synchronization-design.md, this note and interconnect-protocol.md
  was re-anchored to the text its sentence describes (many were stale
  before U47 as well); historical statements cite base `fe39885590`.
  A checker with one expected pattern per cited range (worktree, or
  the base tree after "at base `fe39885590`") found 0 failures in 112
  citations; the round-1 notes fail 55 of 111.  Citations into QEMU C
  sources and docs were not re-audited (U249).

### 13.5 U250: T2 and T3 on spawned link-port peers (2026-12-21)

Worktree `qemu-wt-u250`, branch `qemu/u250`, base `1198e3f158`,
staged.  `test_t2_gpio_across` and `test_t3_link_read_while_waiting`
now run two (T2) or one (T3) `Machine.spawn` children whose Python
peripherals declare `LINK_PORTS` (`tests/pyqemu/lockstep_build.py`
`gpio_src`, `gpio_sink`, `timer_target`); results are read over QMP
(`xp`).  No `child_main` port, no `_test_inject('probe')`: the hand
peer keeps only T6, T7 and T8 (scripted coordinator, `hold_park`,
`second_attach`; the second-attach check moved to
`test_t7_second_attach`).  T3's requester is still an in-test
`PeerLink` client stub (an undeclared peer: a lockstep coordinator does
not spawn one, and a declared one would be parked too); the serving
peer is the spawned child.

- T2: the sink's `link_event` echoes each level on an `out` port, so
  the echo carries the sink's receipt time (stamped by the extension at
  callback return).  Only the a->b crossing is timed, in both signs
  (receipt minus stamp within q + 8); the echoes are counted.  Sender
  stamps are exact: one every 1,024 instructions from base + 8,192 ns.
- T3: the served read raises the peripheral's IRQ output into
  `nrf51_soc.rng`'s `tep_start` (`period_unfiltered_us=0`, SHORTS stop),
  a stock QEMU device that arms a `QEMU_CLOCK_VIRTUAL` timer at the
  current time (`hw/misc/nrf51_rng.c` `calc_next_timeout`).  While
  WAITING its VALRDY stays 0 and no ISR runs; after the next GRANT the
  RNG interrupt reaches the guest before any instruction (ISR `lr - 4`
  and r0 equal the WAITING PC and r0) and CNTVCT reads `wait_vtime +
  16` (the vector branch and the `mrrc`).  This is Q8 (a) on a real
  device timer instead of the hook's probe.
- **Defect found and fixed.**  The G3 service thread sends queued level
  events independently of the time thread's WAITING, so an event
  stamped in quantum k could reach the coordinator after WAITING k and
  the receiver after its GRANT k+1, over the lateness bound.  On base
  the new T2 failed 4 of 18 runs (`peer b: an event 105376 ns late,
  over the quantum tolerance of 100008 ns`).
  - A first fix (flush inside the hook's `wake_clear()`) was rejected in
    review: the hook also wakes on resume, so a whole quantum (post,
    park) could run between that flush and the snapshot, and the
    WAITING still overtook the event (reproduced with a 3 ms send delay
    and 2 ms after the flush: 3 of 3 runs fail, about 192,000 ns late).
  - The fix: `PeerLink(..., before_waiting=)` (`pyqemu/link/peer.py`):
    the time thread calls it after its snapshot showed a new
    announceable park and before it sends that park's WAITING, outside
    the adapter lock.  `_ChildLink` passes `_PortService.flush`
    (`pyqemu/board.py`), which waits until every operation accepted so
    far is handed off.  Every park's operations were posted before the
    park, which comes before the snapshot that saw it, so they are
    covered.  Each taken operation is handed off exactly once, in a
    `finally`, also when serving it raises; `flush()` returns when the
    service stopped, its thread ended, or the session is DOWN, and it
    also waits for operations posted between the handles' attach and
    the thread's start.
  - Evidence: `test_stub_events_before_waiting` (deterministic, no
    QEMU; fails with the first fix's placement: 20,000 ns late), the
    reviewer's 3 ms + 2 ms delays applied to the final code (2 ms between
    `wake_clear()` and `snapshot()`): 6 of 6 T2 runs pass.
- Guarantee and limits: a *level event* queued before a park is on the
  wire before that park's WAITING.  A *request* is handed off when the
  service thread takes it, before its frame is written (its response
  comes through the reader thread, which the time thread must not wait
  for), so a request frame queued in quantum k may follow WAITING k,
  and its completion (`done`) comes whenever the response does.  A
  level queued behind a slow request waits for that request (bounded by
  its deadline).  The CLAIM's first WAITING is sent by the reader thread
  without a flush; operations queued before the first GRANT are stamped
  at the claim instant.  T2's own detection of the race is
  probabilistic (about 1 run in 4 to 5 on base); the deterministic test
  is the stub one.

## Pitfalls

- A TCG kick sets `exit_request`, so a stopped vCPU's wake-up rarely
  reaches the round-robin re-enable; do not build a "fails before"
  test on the parked re-enable path (12.4).
- A snapshot read from another thread sees each `snap_lock` section,
  not each bottom half: write state and ledger in one section.
- `qemu_clock_advance_virtual_time` under TCG does not set anything;
  calling it from the main loop spins with the BQL held (2.2).
- Under icount the boundary timer runs in the vCPU thread: never pause
  vCPUs or disable the clock from its callback (2.5).
- `pause_all_vcpus()` does not keep the virtual clock off under
  icount: the round-robin thread can re-enable it (2.5). Corrected by
  12.4: through a kick or queued work this is a race (the kick sets
  `exit_request` first), seen in the PARKING window, not a certainty.
  Never re-arm a timer "now" while parked without the guard.
- `sleep=on` warp adds host-elapsed time and crosses boundaries;
  `sleep=off` warp crosses them too if no timer caps it (3.4).
- `resume_all_vcpus()` has callers outside the hook; a hold built only
  on `cpu->stop` is released by a reset or `cont` (3.4).
- QEMU accepts `-icount shift=auto,sleep=off` despite its
  documentation (section 11); validate in pyqemu.
- A boundary timer marked `QEMU_TIMER_ATTR_EXTERNAL` is invisible to
  warp (`accel/tcg/icount-common.c:336-337`).
- The attach parks the peer before CLAIM, while WAITING is held back:
  the CLAIM handler must send that first WAITING itself (the attach
  instant), as the park's wake came before the claim (13.1).
- A lockstep peer's link DOWN must stop its machine; without the stop
  a WAITING child parks forever (13.1).

## References

- [`synchronization-design`](synchronization-design.md) — U45 policy,
  sections 2.2, 3.4, 4, 7, 10.
- [`interconnect-protocol`](interconnect-protocol.md) — sections 6, 8,
  9 and 10.
- [`qemu-global-state`](qemu-global-state.md) — per-child virtual
  clock.
- [`python-peripheral-api`](python-peripheral-api.md) — G3 execution
  model.
- [`multi-instance-isolation`](multi-instance-isolation.md) — D1
  consequences.
- `.agents/decisions.md` — D1 (`:128-142`), D4 (`:144-154`), D5
  (`:156-165`), D6 R2 (`:167-193`), D33 and D52 (D33 amended by D52).
- QEMU docs: `docs/devel/tcg-icount.rst`, `docs/devel/replay.rst`,
  `docs/devel/multiple-iothreads.rst`, `docs/system/security.rst`,
  `qemu-options.hx` (`-icount`).
- QEMU source: `include/qemu/timer.h`, `util/qemu-timer.c`,
  `util/main-loop.c`, `system/qtest.c`, `accel/qtest/qtest.c`,
  `system/cpus.c`, `system/cpu-timers.c`, `system/runstate.c`,
  `cpu-common.c`, `hw/core/cpu-common.c`,
  `include/system/cpu-timers-internal.h`, `include/exec/icount.h`,
  `accel/tcg/icount-common.c`, `accel/tcg/tcg-accel-ops-icount.c`,
  `accel/tcg/tcg-accel-ops-rr.c`, `accel/tcg/tcg-accel-ops.c`,
  `accel/tcg/tcg-all.c`.
- Harness: `pyqemu/qemu/_qemu.pyx`, `pyqemu/qemu/pyqemu-board.{c,h}`,
  `pyqemu/board.py`, `pyqemu/link/`.
