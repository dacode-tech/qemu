# pyqemu gdb endpoints: multi-core and multi-instance debugging

Store: qemu:U410 · Epic: E11 · Signed decision: qemu:D91 ·
Implementation: qemu:U490 · Related: qemu:U407 (GICD main-thread
guard), qemu:U421 (gdb-stub register numbering of `CPU.register`),
qemu:U488 (M0 + UART link to DK2), D1, D23, D80, D82 · Base:
`1c0f0bf0ce` · Date: 2026-12-31.

Status: **signed 2026-12-31, user (qemu:D91)**: GD1-GD8 in section 4
are resolved as recorded there; **implemented by qemu:U490** (section
11 records what landed, the deviations and the answered Qs; the P
names of section 4 exist now).  Generic,
cross-board: any pyqemu machine, with the STM32MP1-DK2 as worked
example.  Markers: **O** read in this tree at note time, **P** a name or
behaviour approved by D91 but not yet landed, **Q** open/unverified.

## 1. Facts: QEMU gdbstub (system mode)

| # | Fact | Where |
|---|---|---|
| O1 | `-gdb dev` queues a `DEV_GDB` config; `-s` is `-gdb tcp::1234` (all interfaces); `-S` only clears `autostart` | `system/vl.c:3210-3227`, `qemu-options.hx:5118-5189`, `include/gdbstub/enums.h:12` |
| O2 | The stub starts in `qemu_machine_creation_done()`, i.e. after board init (pyqemu's `build` hook), before the VM runs | `system/vl.c:2798`, `:2829` |
| O3 | Refused with no CPU or an accel without guest debug (TCG has it) | `gdbstub/system.c:341-351` |
| O4 | `tcp:` gets `,wait=off,nodelay=on,server=on` appended; any other string is a plain chardev spec (`unix:...` needs its own `server=on,wait=off`, else chardev creation blocks for a client); `chardev:<id>` reuses an existing chardev; `none` disables | `gdbstub/system.c:360-383`, `chardev/char.c:797` |
| O5 | `stdio` installs a SIGINT handler that `vm_stop`s | `gdbstub/system.c:366-372`, `:222-227` |
| O6 | The stub chardev label is `gdb`; `query-chardev` reports the bound address (incl. the port picked for port 0, as `ChardevInfo` already parses) | `gdbstub/system.c:378`, `pyqemu/board.py:2019-2043` |
| O7 | One stub per process: `gdbserver_state`/`gdbserver_system_state` are process globals; a second start replaces the first | `gdbstub/gdbstub.c:59`, `gdbstub/system.c:42`, `:398-402` |
| O8 | Each `cpu-cluster` is a GDB process (pid = cluster-id + 1); CPUs not in a cluster form one default process; processes are sorted by pid | `gdbstub/system.c:279-333`, `gdbstub/gdbstub.c:203-214`, `:2499-2525` |
| O9 | Thread id = `cpu_index + 1`, `p<pid>.<tid>` with `multiprocess+`; `ThreadExtraInfo` names type and path only with >1 process, else `CPU#n [running]` | `gdbstub/gdbstub.c:676-684`, `:1646-1656`, `gdbstub/system.c:58-61` |
| O10 | On connect only the first process is attached and the VM is paused (`vm_stop(PAUSED)`); other inferiors need `extended-remote` + `add-inferior`/`attach` | `gdbstub/system.c:86-107`, `docs/system/gdb.rst:102-135` |
| O11 | All-stop only: `vCont;c;C;s;S`, no non-stop (`QNonStop` has no handler in `gdbstub/`); `c` is `vm_start()` unless reset is needed; per-thread step via `gdb_continue_partial` | `gdbstub/gdbstub.c:1406-1408`, `gdbstub/system.c:550-561` |
| O12 | Stop replies come from a VM state-change handler; a stop emits QMP `STOP` like any `vm_stop` | `gdbstub/system.c:123-219` |
| O13 | All stub I/O runs in chardev handlers on the main-loop thread (`current_cpu == NULL`); memory access is `cpu_memory_rw_debug()` → `address_space_rw()` and reaches MMIO; Arm debug translation sets `attrs.debug` | `gdbstub/system.c:261-277`, `:408-411`, `system/physmem.c:4082-4124`, `target/arm/ptw.c:4121` |
| O14 | `monitor <cmd>` (qRcmd) runs HMP over the gdb link | `gdbstub/system.c:390-397`, `:511-535` |
| O15 | `qemu_cleanup()` sends `W<code>` and closes the stub | `system/runstate.c:1139-1140`, `gdbstub/system.c:428-445` |
| O16 | HMP `gdbserver [dev]` starts/stops the stub at run time; there is no QMP command for it | `hmp-commands.hx:454-463`, `monitor/hmp-cmds.c:353-365` |
| O17 | Clusters are not only a gdb notion: loose CPUs must be identical, TCG keys TBs on the cluster; CPUs must be cluster children before its realize | `include/hw/cpu/cluster.h:29-62`, `hw/cpu/cluster.c:37-71` |
| O18 | U407's guard is **not** in this tree: `gic_get_current_cpu()` dereferences `current_cpu` when `num_cpu > 1`, so a gdb `m` read of a 2-CPU GICD from the main loop is a NULL dereference | `hw/intc/arm_gic.c:59-65` |
| O19 | Security: the gdb socket is unauthenticated, gives guest code execution and, under TCG (outside the security boundary), host code execution | `docs/system/gdb.rst:229-242`, `docs/system/security.rst:64-77`, `:300-325` (monitor is a privileged interface) |

## 2. Facts: pyqemu today

| # | Fact | Where |
|---|---|---|
| O20 | No `-gdb`/`-s` anywhere in `pyqemu/`; the construction always passes `-preconfig -S` and the VM starts in `Machine.run()` → `_run_main_loop()` → `vm_start()` | `pyqemu/qemu/_qemu.pyx:5458-5460`, `:2526-2569`, `pyqemu/board.py:4298-4315` |
| O21 | Options become argv in `_validate_local()`; allowlists `_LOCAL_OPTS`/`_SPAWN_OPTS`; extra argv reaches `_Construction` via `Machine._local` | `pyqemu/board.py:303-307`, `:403-461`, `:2592-2620` |
| O22 | `Machine.local`: one machine per process, no fork afterwards; `Machine.spawn`: child process over QMP (D1, D23) | `pyqemu/board.py:13-22`, `:2547`, `:4419` |
| O23 | Spawned child: QMP on an inherited socketpair, ready report, then `machine.run()` | `pyqemu/board.py:5807-5891` (`:5848-5849`, `:5882`, `:5886`) |
| O24 | `SpawnedMachine.chardevs` lists every `query-chardev` entry except `pyqemu-qmp`, so a `gdb` chardev would appear as-is | `pyqemu/board.py:289`, `:5043-5051` |
| O25 | `add_cpu` parents CPUs at `/machine/cpu[n]`; there is no cluster API, so every pyqemu machine is one gdb process | `pyqemu/board.py:2722` |
| O26 | `CPU.register(n)` already uses gdb-stub numbering (U421) | `pyqemu/board.py:655-668`, `pyqemu/qemu/pyqemu-board.c:1157-1167` |
| O27 | Python peripherals receive `attrs.debug` | `pyqemu/qemu/pyqemu-peripheral.c:231-237`, `pyqemu/peripheral.py:436` |
| O28 | Launcher (D82) creates no machine and only sets env; console/chardev setup is the script's | `pyqemu/cli.py:6-10`, `:48-53` |
| O29 | Link handlers run on a link thread, independent of the VM run state; lockstep `run_until(timeout)` is caller-bounded | `pyqemu/board.py:5633-5656`, `pyqemu/link/coordinator.py:1039-1046` |
| O30 | DK2 = two `cortex-a7-arm-cpu` (`cpus=2`); the M4 second instance is not built yet (G9) | `pyqemu/machines/stm32mp157.py:45-54`, `:548`, `.agents/knowledge/patterns/stm32mp1-bringup.md:1623-1629` |
| O31 | Host `/usr/bin/gdb` here has no Arm support (`set architecture arm` → undefined); no `gdb-multiarch` | probe 2026-12-31 |

Consequence: **one pyqemu instance = one process = at most one gdb
endpoint** (D1 shape, not a limitation to work around); a second
instance is a second endpoint.  Today (O25) an instance's CPUs are the
threads of one inferior; with the D91 cluster support (GD6) each
`cpu-cluster` of the instance is its own inferior on that endpoint.

Additional facts for GD6 (O, read 2026-12-31):

| # | Fact | Where |
|---|---|---|
| O32 | QEMU's order: create the cluster, create the CPUs as its (unrealized) children, realize the cluster (sets `cluster_index`), then realize the CPUs | `hw/arm/xlnx-zynqmp.c:386-388`, `:463-464`, `:539`, `:564` |
| O33 | TCG reads `cluster_index` into the CPU's cflags at vCPU start, so a CPU realized before its cluster stays `UNASSIGNED` | `accel/tcg/tcg-accel-ops.c:66`, `hw/core/cpu-common.c:293` |
| O34 | `cluster-id` < `MAX_CLUSTERS` (8-bit TCG field); an empty cluster asserts at realize | `include/hw/cpu/cluster.h:64`, `hw/cpu/cluster.c:59-71` |

## 3. Mapping

- **Threads:** every CPU is a thread `p<pid>.<cpu_index+1>` (O8, O9).
  Without clusters pid is 1 (O25).  DK2: threads 1.1, 1.2 = A7 CPU0,
  CPU1.
- **Inferiors within one endpoint (GD6, signed):** each `cpu-cluster`
  is a gdb process, pid = cluster-id + 1; loose CPUs form the default
  process after the highest pid (O8).  One instance with an A-profile
  cluster and an M-profile cluster appears as inferiors 1 and 2 on one
  endpoint (`extended-remote`, `add-inferior`, `attach 2`, `set
  schedule-multiple on`; O10).  Clusters also give TCG the per-cluster
  TB grouping heterogeneous CPUs need (O17, O33), so they are a board
  feature first and a gdb feature second.
- **Endpoints across instances:** one per spawned child.  GDB 10+
  multi-target can hold several in one session (`add-inferior
  -no-connection`, `inferior N`, `target extended-remote ...`), or use
  one gdb per endpoint.
- **Stops are per instance:** a gdb stop pauses the whole instance,
  every cluster in it (all-stop, O11), and nothing else.  Performance
  mode: peers keep running; link frames to the stopped peer queue
  (O29).  Lockstep: the barrier waits for the stopped peer, so the group
  stalls and `run_until(timeout)` raises at its timeout (O29; Q: exact
  effect on the vclock park/resume path,
  `pyqemu/qemu/pyqemu-vclock.c:210-224`).

## 4. Signed choices (qemu:D91, 2026-12-31)

Names below (`gdb=`, `GdbEndpoint`, `allow_remote`, `Machine.gdb`,
`SpawnedMachine.gdb`, `Machine.add_cluster`, `cluster=`) are approved
names, not yet landed (P); qemu:U490 implements them.

### GD1 — where the option lives: `gdb=` + D82 launcher default
- `gdb=` on `Machine.local` and `Machine.spawn` (joins `_LOCAL_OPTS`,
  emitted by `_validate_local`, O21); per instance by construction.
- The D82 launcher flags are honoured: a launcher flag sets the
  *default transport* (exported to the script's environment, O28),
  which a `Machine` without an explicit `gdb=` uses; default off.  A
  default must stay per instance (port 0, or a per-instance unix path in
  the 0700 directory), and an explicit `gdb=` (including off) wins.  The
  flag and environment spelling are U490's to propose (not named in
  D91).
- Not chosen: a machine IR/profile field.  Later addition: run-time
  `SpawnedMachine.start_gdb()` over HMP `gdbserver` (O16).

### GD2 — value spelling (accepted as proposed)
- `gdb=True`: TCP `127.0.0.1`, port 0.  A string of a narrow grammar:
  `'tcp:HOST:PORT'` (PORT may be 0), `'unix:PATH'` (pyqemu appends
  `server=on,wait=off`, O4), `'chardev:NAME'` (a `Machine.add_chardev`
  socket from `build`; valid because the stub starts after the hook,
  O2).  Or `GdbEndpoint(tcp=(host, port) | unix=path, wait=False,
  allow_remote=False)`.  Checked before QEMU (pyqemu error rules).
- Refused: `stdio` (a spawned child's stdio is the captured output;
  O5's SIGINT handler would fight Python's) and raw pass-through of
  QEMU's `-gdb` string.

### GD3 — stop at start: `wait=True`
The VM is already held until `run()` (O20); `wait=True` makes
`_run_main_loop` skip `vm_start()`.  Release by gdb `c` (`vm_start`,
O11) or QMP `cont` (spawned).  Lockstep keeps the vclock attached before
the first continue (as `_child_main` does before `run`, O23).

### GD4 — reporting: `Machine.gdb` / `SpawnedMachine.gdb`
The existing `ChardevInfo` of label `gdb` (O6, O24: `.tcp`, `.unix`,
`.connected`), also carried in the child's ready report.  Q for U490:
whether `SpawnedMachine.chardevs` hides `gdb` (and the stub's internal
HMP chardev, generated id, O14/`chardev/char.c:1113-1126`, not verified
in `query-chardev`).

### GD5 — defaults and host exposure
Off by default (no `-gdb`, no behaviour change); TCP binds loopback; a
non-loopback host needs explicit `allow_remote=True`; `tcp::PORT`
(empty host) is refused; unix sockets go in a 0700 directory (e.g.
under `PYQEMU_STATE_DIR`).  Port collisions surface as `LaunchError`
(spawn) / `QEMUError` (local).  User docs state (O19) that the endpoint
equals the monitor (O14) and, under TCG, host code execution: a
deployment exposure, not a QEMU vulnerability (TCG is outside the
boundary, `docs/system/security.rst:64-77`).

### GD6 — CPU clusters in one instance: planned from the beginning
The user rejected deferring.  Cluster support is part of U490 and comes
before the gdb option in the work order (section 8):
- `Machine.add_cluster(...)` creates a `cpu-cluster` QOM object under
  the machine (optional `cluster_id`, else the next free id; below
  `MAX_CLUSTERS` = 255, O34); `Machine.add_cpu(typename, cluster=c, ...)` parents the CPU
  under `c` instead of `/machine/cpu[n]` (O25).
- Ordering is the constraint (O32, O33): every CPU of a cluster must be
  its child before the cluster realizes, and the cluster must realize
  before its CPUs, or TCG keeps them `UNASSIGNED`.  `add_cpu`, which
  realizes at once today, therefore defers realize for a clustered CPU
  until the cluster is realized (an explicit cluster step or the end of
  `build`); the exact trigger is U490's to propose.  An empty cluster is
  refused before QEMU (O34 asserts).  The smp count (`cpus=`, D67)
  counts every CPU, clustered or loose.
- Results: heterogeneous CPUs in one instance with correct TCG TB
  grouping (O17); multiple gdb inferiors per endpoint (O8); loose CPUs
  keep working unchanged (default process).

### GD7 — cross-instance stop coordination
None now; each endpoint is independent (section 3).  Later option: a
coordinator that `stop`s all peers on a peer's QMP `STOP` (O12).

### GD8 — Linux user-space debugging route
Tests use the QEMU stub with kernel symbols (`vmlinux`) plus a VA
breakpoint on a static, non-PIE test program's marker function,
conditioned on a magic register value (a TCG breakpoint is by virtual
address and matches any process, `docs/system/gdb.rst:71-81`).
In-guest `gdbserver` over a UART or network link stays optional (Q:
gdbserver not checked in the OpenSTLinux catalogue).

## 5. Lifetime, threads, hazards

- Created at machine-creation-done (O2), before `Machine.local`
  returns; the listener is bound then, but packets are served only
  while the main loop runs: during `Machine.run()` locally, always in a
  spawned child after its ready report (O13, O20, O23; Q: confirm a
  client connecting before `run()` is served once it starts).
- Closed by `qemu_cleanup()` (O15) inside `Machine.close`; the client
  sees `W<code>` or EOF.  No pyqemu-side object owns it; nothing to
  release from `__del__`.
- Every stub access runs on the main-loop thread with the BQL,
  `current_cpu == NULL` (O13): device models that read `current_cpu`
  in MMIO paths crash on a gdb `m`/`M` of their registers.  Known:
  `arm_gic` with >1 CPU (O18) until U407's guard lands; U407 is a
  prerequisite for safe DK2 GICD inspection from gdb.
- Python peripherals' `read`/`write` run for gdb memory accesses on the
  main loop (D4) with `attrs.debug=True` on Arm (O13, O27): a
  side-effecting register (FIFO pop, clear-on-read) should check
  `attrs.debug`.  Document in `python-peripheral-api.md`.
- One stub per process (O7) matches D1; no new mutable global is
  needed.  Do not run a second `gdbserver` start in a child (it
  replaces the first).
- A cluster is a machine child with the machine's lifetime: released by
  `Machine.close` with the other wrappers; a clustered CPU that fails
  realize poisons the construction like any CPU (D26).

## 6. Worked example: DK2 + second Cortex-M instance

```python
# P: approved by D91, implemented by U490
dk2 = Machine.spawn('arm', 'pyqemu.machines.stm32mp157c_dk2:build',
                    cpus=2, link=coord, peer_id='dk2',
                    gdb=GdbEndpoint(tcp=('127.0.0.1', 0), wait=True))
mcu = Machine.spawn('arm', 'm0_board:build', link=coord, peer_id='m0',
                    gdb=f'unix:{rundir}/m0.gdb')  # rundir: 0700
print(dk2.gdb.tcp, mcu.gdb.unix)
```

- **DK2 endpoint:** threads 1.1/1.2 = A7 CPU0/CPU1 (O9); `info
  threads`, `thread 2`, `x/4wx` on DDR work.  With `wait=True`, gdb
  `continue` releases the boot ROM stub/TF-A.  Kernel: `file vmlinux`,
  `hbreak`/`break` on kernel symbols.  User program: see GD8.  GICD
  inspection needs U407 (O18).  Putting the two A7s in one
  `add_cluster()` keeps one inferior and gives the cluster an explicit
  id; it does not change the board.
- **M4 instance (stm32mp1-bringup G9, not built, O30)** or the **M0
  instance of U488:** its own endpoint, one thread; load its firmware
  ELF in a second gdb (or a second inferior with `-no-connection` in
  one multi-target gdb).  Stopping it does not stop the DK2 (section 3).
- **Single-instance alternative (GD6):** a board that hosts the A7
  cluster and a Cortex-M cluster in one instance shows both as
  inferiors 1 and 2 of one endpoint, stopped together (all-stop).  The
  DK2 keeps the M4 as a second instance (D59/D60); the single-instance
  shape is for boards that want it and for the U490 cluster tests.
- **U488 relation:** the M0+UART demo is the natural end-to-end target
  for the multi-instance test: break in the M0 UART TX path, step,
  continue, and see the byte reach the Linux verifier on DK2; in
  lockstep, the DK2 stalls while the M0 is stopped.  U488 owns the
  board, firmware and verifier; this feature needs only `gdb=` on both
  spawns.

## 7. Test plan

No real gdb is required for the automated tests (O31): add a small
**Python GDB RSP client** under `tests/pyqemu/` (framing, checksum, ack,
`\x03`, `qSupported:multiprocess+`, `?`, `qfThreadInfo`, `Hg`, `g`/`p`,
`m`, `Z0`/`z0`, `vCont`, `vAttach`, `D`; TCP and unix).

| Test | Proves |
|---|---|
| T1 option unit tests (no QEMU) | spellings → argv; loopback default; refusals (`stdio`, raw `-gdb`, `tcp::P`, remote without `allow_remote`, bad path); `server=on,wait=off` appended for unix; launcher default honoured, explicit `gdb=` wins |
| T2 local machine, `cpus=2`, port 0 | `Machine.gdb.tcp` has the bound port; `qfThreadInfo` = `p1.1,p1.2`; `p` of the PC number equals `CPU.register` (O26) |
| T3 start-stopped (spawn) | `query-status` not running (`prelaunch`, section 11) before connect; no instructions retired; `vCont;c` (or QMP `cont`) starts it |
| T4 breakpoint | tiny loop blob via `Machine.load`; `Z0` then continue → `T05thread:p1.0N;` |
| T5 multi-thread | `\x03` stops all CPUs (all-stop); `vCont;s:p1.2` steps one; continue resumes both |
| T6 two instances | two spawns, port 0 each: distinct endpoints; stopping A leaves B `running` |
| T7 debug attrs | Python peripheral sees `attrs.debug` on an RSP `m` read and the guest read does not |
| T8 lockstep stall | stopped peer makes `run_until(timeout)` raise; continue recovers (documents section 3) |
| T9 teardown | close with a client attached: client gets `W`/EOF; no orphan child; one ASan run |
| T10 failure | port in use → `LaunchError`; malformed endpoint → `ValueError` before launch |
| T11 GICD read (after U407) | 2-CPU GICD `m` read warns, does not crash |
| T12 clusters, no gdb | two clusters of different CPU types in one instance: each CPU's `cluster_index` = its cluster id (read back via QOM/test hook), both execute their own blob; empty cluster and duplicate/out-of-range id refused before QEMU |
| T13 cluster inferiors | the T12 machine over RSP: `vAttach;2`, `qfThreadInfo` lists `p1.*` and `p2.*`; `ThreadExtraInfo` names type and path (O9); a breakpoint in cluster 2 reports a `p2.` thread |

Manual (needs `gdb-multiarch` or an Arm gdb): real gdb on the DK2 Linux
boot (two threads, kernel breakpoint, user test program marker per
GD8), on the M0/M4 instance, a multi-target session with both, and a
two-cluster instance with two inferiors; record commands and logs as
evidence.

## 8. Work order (qemu:U490)

U490 implements gdb endpoints and CPU clusters; clusters come first
because they change CPU construction and the gdb thread/inferior
mapping the endpoint tests assert.
1. Clusters (GD6): `Machine.add_cluster`, `add_cpu(cluster=)`, the
   deferred-realize ordering, validation; T12.
2. Endpoint option (GD1, GD2, GD5): `gdb=`/`GdbEndpoint`, argv, launcher
   default; T1, T10.
3. Stop-at-start and reporting (GD3, GD4): `wait=True`, `Machine.gdb`/
   `SpawnedMachine.gdb`, ready report; T2, T3.
4. RSP client and behaviour tests: T4-T9, T13; T11 after U407.
5. Docs (below); the manual checks of section 7 as evidence.

## 9. Docs plan

- This note; the D91 entry in `.agents/decisions.md` (separate docs
  worktree).
- With U490: `board.py` module docstring (a "Debugging" paragraph next
  to the console one, and clusters with the CPUs), `high-level-api.md`
  (options list, `add_cluster`/`cluster=`), a runnable recipe in
  `workflows/high-level-api.md` (or a new `workflows/pyqemu-gdb.md`),
  `cli.py` docs (the launcher default flag), `python-peripheral-api.md`
  (`attrs.debug` for side-effecting reads), `stm32mp1-bringup.md` (DK2
  endpoint, U407 dependency, M4 G9 endpoint), U488's note (gdb on the
  M0 instance).

## 10. Resolved choices (D91, signed 2026-12-31)

| Id | Chosen |
|---|---|
| GD1 | `gdb=` on `Machine.local`/`spawn`, honouring D82 launcher flags as the default transport; default off; `start_gdb()` later |
| GD2 | as proposed: `True` / `tcp:HOST:PORT` / `unix:PATH` / `chardev:NAME` / `GdbEndpoint`; `stdio` and raw `-gdb` refused |
| GD3 | `wait=True` stop-at-start |
| GD4 | `Machine.gdb`/`SpawnedMachine.gdb` as `ChardevInfo` + ready report |
| GD5 | off by default, loopback only, explicit `allow_remote`, `tcp::PORT` refused, unix socket in a 0700 directory |
| GD6 | clusters in one instance planned from the beginning: `add_cluster()`/`cluster=`, first in U490 |
| GD7 | no cross-instance stop coordination now |
| GD8 | stub VA breakpoint + static marker test program for tests; in-guest gdbserver optional |

## 11. U490 implementation (2026-12-31)

User sign-off (D91 follow-up, 2026-12-31): the new public names below
(`--gdb tcp|unix`, `--gdb-wait`, `PYQEMU_GDB`/`PYQEMU_GDB_WAIT`,
`GdbEndpoint(chardev=)`/`allow_remote=`, `Cluster`/`Cluster.realize()`/
`MAX_CLUSTERS`, `Machine.clusters`, `CPU.cluster_index`, `gdb_endpoint`,
`gdb_default`/`GDB_ENV`, new `__all__` exports), the post-construction
`gdbserver_start()` mechanism instead of `-gdb`, and the `add_chardev`
GD5 refusal for a chardev named as a gdb endpoint are approved.

Landed (staged in `qemu-wt-u490`, branch `qemu/u490`; recipe
[`workflows/pyqemu-gdb.md`](../workflows/pyqemu-gdb.md)):

- **Clusters (GD6):** `Machine.add_cluster(cluster_id=None)` → `Cluster`
  (`/machine/cluster[<id>]`, `.id`, `.cpus`, `.realized`, `.realize()`),
  `Machine.add_cpu(type, cluster=c)` (parented as `<cluster>/cpu[k]`
  through `_Construction._add_child(..., parent=)`, realize deferred),
  `Machine.clusters`, `CPU.cluster_index`, `MAX_CLUSTERS`.  Trigger
  (U490's to propose): explicit `Cluster.realize()`, else every
  unrealized cluster is realized when `build` returns (inside the hook,
  before the smp count check).  C: `pyqemu_board_cpu_cluster_index()`.
- **Endpoint (GD1, GD2, GD5):** `gdb=` in `_LOCAL_OPTS`, `GdbEndpoint`
  (`tcp=`, `unix=` incl. `unix=True`, `chardev=`, `wait`,
  `allow_remote`), `gdb_default()`.  Launcher spelling (U490's to
  propose): `pyqemu --gdb tcp|unix [--gdb-wait]` → `PYQEMU_GDB`,
  `PYQEMU_GDB_WAIT`.  `GdbEndpoint(chardev=)` was added beside the
  `'chardev:NAME'` string so that a chardev endpoint can take `wait`.
- **Deviation from GD1's "emitted by `_validate_local`":** the endpoint
  is not an argv `-gdb`.  QEMU starts `-gdb` with
  `foreach_device_config_or_exit()` (`system/vl.c:2829`), which exits
  the process on a busy port, contrary to GD5's QEMUError/LaunchError.
  `Machine._start_gdb()` calls `pyqemu_board_gdb_start()` →
  `gdbserver_start()` right after the construction (machine-ready, VM
  not started: the same point as O2).  A spawned child starts it after
  `Machine._local` and reports a failure in phase `setup`
  (`LaunchError`).  `pyqemu_board_gdb_start()` also checks a
  `chardev:` device (exists, socket, no frontend) because
  `gdbserver_start()` attaches with `&error_abort`.
- **GD3:** `_run_main_loop(start=False)`; QMP `cont` and gdb `c` start
  the VM; lockstep attach unchanged (T8b below).
- **GD4:** `Machine.gdb`, `SpawnedMachine.gdb` (`ChardevInfo`, live over
  `query-chardev`, else the ready report's snapshot),
  `.gdb_endpoint`; the ready report carries `{'label', 'filename'}`.
  Q answered: `SpawnedMachine.chardevs()` keeps `gdb` and hides QEMU's
  generated `#...` ids (the stub's HMP chardev is in `/chardevs`).
- **Review fixes (2026-12-31):** `chardev:` endpoints get the GD5 rules
  (loopback TCP, 0700 Unix directory) in `add_chardev` and again before
  the stub starts, unless `allow_remote=True`; `GdbEndpoint` is
  immutable; a Unix path with `,`/`=`/NUL is refused; the `unix=True`
  directory is removed on every early failure path (`Machine._local`
  import/construction setup, `Machine.spawn` setup and launch); a
  machine without a CPU and an endpoint is a clear `ValueError` (with
  `--gdb`, a CPU-less helper such as the U328 uplink child needs
  `gdb=False`).  Second review: `PYQEMU_GDB_WAIT` is read only with `PYQEMU_GDB`
  set; `gdb='unix:'` is a clear ValueError; the `unix=True` directory
  falls back silently to the temporary directory when
  `PYQEMU_STATE_DIR` is unset or not a directory (documented).  checkpatch on the full patch: 0 errors, 2 expected
  warnings (no SPDX line in the new `.md`, the MAINTAINERS reminder for
  new files); on the C diff: 0/0.
- **Unix sockets:** an explicit path must be in a directory owned by the
  user with no group/other bits, and must not exist unless it is a
  socket (QEMU unlinks before bind).  `unix=True` and the `unix`
  launcher default make a `mkdtemp` (0700) directory under
  `PYQEMU_STATE_DIR` (else the temp directory), removed by
  `Machine.close` / when the child is reaped.

Facts confirmed or corrected while implementing:

- O9 correction: with more than one process `ThreadExtraInfo` gives the
  type and the **QOM path component** (`cortex-a7-arm-cpu cpu[0]
  [running]`), not the full path (`test_cluster_inferiors`).
- §5 Q answered: a client that connects before `Machine.run()` is served
  once the main loop runs (`test_local`).  The client must not use the
  wrappers meanwhile (BQL held by the main loop).
- §3 Q answered: a gdb-stopped lockstep peer stalls the barrier;
  `run_until(timeout)` raises `TimeoutError`, the run stays usable, and
  gdb `continue` lets the next `run_until` complete (`test_lockstep_stall`;
  a `wait=True` peer likewise until QMP `cont`, `test_lockstep_wait`).
- The stub's `?` reply right after connect is `T05...`; gdb `k` stops
  a local machine's `run()` with status 0.
- T3 wording correction: a `wait=True` spawned machine reports QMP
  `query-status` `{"status": "prelaunch", "running": false}` before a
  debugger connects (pyqemu's `-S` construction never started it); the
  stub's connect then pauses it (`paused`/`debug`), and QMP `cont` or
  gdb `continue` starts it (`test_wait_start` pins `prelaunch`).
- Loose CPUs on a machine with clusters are QEMU's default process at
  the highest cluster pid + 1, not pid 1 (`gdbstub/gdbstub.c:2499-2520`).
- `cortex-a7` and `cortex-r5f` in two clusters of one instance both
  execute (`test_cluster_run`).

Tests (`tests/pyqemu/test_gdb.py` with `tests/pyqemu/gdb_rsp.py`):
T1 `test_options`, `test_launcher_flags`; T2 `test_local`; T3
`test_wait_start`; T4/T5 `test_breakpoint_and_threads`; T6
`test_two_instances`; T7 `test_debug_attrs`; T8 `test_lockstep_stall`,
`test_lockstep_wait` (need protobuf; SKIP otherwise); T9
`test_teardown`; T10 `test_failures`, `test_local_port_busy`,
`test_local_no_cpu`, `test_gdb_dir_cleanup`, `test_check_gdb_chardev`,
`test_chardev_guards` (the C guards: no chardev, not a socket, already
in use),
`test_unix_default_and_chardev` (incl. the chardev GD5 refusals and
`allow_remote`); T12 `test_cluster_api`,
`test_cluster_run`, `test_cluster_empty`; T13 `test_cluster_inferiors`.
**Not done:** T11 (GICD read) waits for qemu:U407; the manual real-gdb
checks of section 7 were not run (no Arm gdb / gdb-multiarch on this
host, O31).  U488 has no note in this tree yet; its gdb use is recorded
here (section 6) and in `stm32mp1-bringup.md` section 6.4.
