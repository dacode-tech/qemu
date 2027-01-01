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
| O18 | **Corrected by qemu:U407 (commit `ed39edd744`):** `gic_get_current_cpu()` with `num_cpu > 1`, outside qtest and `current_cpu == NULL` (monitor, gdb, pyqemu main thread) now emits `warn_report_once("gic_get_current_cpu: no current CPU; using CPU 0")` and returns CPU 0 instead of dereferencing NULL. A gdb `m` read of a 2-CPU GICD warns once and returns the reset values (T11) | `hw/intc/arm_gic.c:60-77` |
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
| O31 | Host `/usr/bin/gdb` here has no Arm support (`set architecture arm` → undefined); no `gdb-multiarch`; still true 2027-01-01 (probe 2026-12-31; no package installed) | probe 2026-12-31 |
| O35 | An Arm debug read (`cpu_memory_rw_debug()`) takes the CPU's own address space: the A7 resets in secure SVC with EL3 `SCR.NS == 0`, so the debug translation sets `attrs.secure` and the read uses the CPU's `secure-memory` view. The DK2 GIC is in the system memory both views show, so an RSP `m` of `GIC_BASE+0x1000` reaches GICD and returns TYPER `(typer & 0x1f == 7, (typer >> 5) & 7 == 1)`, IIDR `0x043b`, CTLR `0` (T11, proven by running) | `target/arm/ptw.c:4117-4125`, `pyqemu/machines/stm32mp157.py:974-975`, `:1433-1434`, `tests/pyqemu/test_gdb.py` `test_gicd_gdb_read` |
| O36 | T8 lockstep tests skip for two independent reasons: the build pyvenv lacks the protobuf runtime until `pyvenv_pyqemu_group` is compiled, and `--gendir` needs the generated `<build>/pyqemu/link/link_pb2.py` (`pyqemu-link-schema` custom target). `meson test --no-rebuild` skips that custom target; plain `meson test` builds it as a declared test dependency | `pythondeps.toml:53-62`, `pyqemu/link/meson.build`, `tests/pyqemu/meson.build:834-852` |
| O37 | The RSP `P` packet writes a core register (`P<reg>=<hex bytes in target order>`; Arm A32 uses little endian, symmetric with `p`); QEMU's gdbstub has no conditional-breakpoint packet, so GD8's condition lives in the test program | `gdbstub/gdbstub.c:1225-1239`, `target/arm/gdbstub.c:67-116` |
| O38 | HMP `gdbserver <dev>` over QMP `human-monitor-command` returns `Waiting for gdb connection on device '<dev>'\r\n` on success; on failure in this tree the QEMU error text (`gdbstub: meaningless to attach gdb to a machine without any CPU.`) comes back in the reply, while the child's stderr carries the startup `-mon` deprecation warning. `start_gdb()` detects success from the reply, prefers a non-empty failure reply and falls back to the child's stderr tail; `query-chardev` confirms the stub chardev. `frontend-open` refuses an attached **and open** frontend; a QOM walk of the machine's string properties (`chardev`, `chardev0`..`7`, `chrA`/`chrB`, `chrdev`, `serialN`, `parallel`) refuses a device frontend even when closed. This is Python-side only: a direct HMP `gdbserver chardev:NAME` bypass still reaches `gdbserver_start()` with `&error_abort` and aborts QEMU on an attached frontend (accepted residual, follow-up debt qemu:U505) | `monitor/hmp-cmds.c:353-370`, `gdbstub/system.c:407`, probe 2027-01-01 |
| O39 | The U328 host uplink child is a raw `qemu-system-* -M none -nodefaults` process launched by `EthUplink.argv()`/`subprocess.Popen`, not a pyqemu `Machine`; `PYQEMU_GDB` is not read by QEMU and does not reach it. No in-tree CPU-less pyqemu `Machine` helper exists (the only CPU-less pyqemu machines are tests); the strict launcher rule stays | `pyqemu/link/uplink.py:165-166`, `:276-287` |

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
- Not chosen: a machine IR/profile field.  Run-time start: approved by
  the user 2027-01-01 as `SpawnedMachine.start_gdb(endpoint=None)` over
  HMP `gdbserver` (O16) and implemented by qemu:U498 (section 11).
  `endpoint` has the `gdb=` grammar and None means TCP `127.0.0.1` port
  0, not `gdb_default()`.  `wait=True` is refused (the VM is already
  running); the returned `GdbEndpoint` carries the bound TCP port or
  generated Unix path, while a `chardev:NAME` endpoint carries only the
  chardev name and `gdb` (`ChardevInfo`) has its address; one stub per
  process, so a child launched with `gdb=` or a second `start_gdb()`
  raises MachineError.  A child launched with `gdb=False`
  (the way to combine it with the launcher's `--gdb` default) is the
  intended use.  `Machine.local` is not extended.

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
  in MMIO paths crash on a gdb `m`/`M` of their registers.  `arm_gic`
  with >1 CPU is guarded by qemu:U407 (commit `ed39edd744`, O18): a
  main-thread GICD read warns once and falls back to CPU 0, so DK2 GICD
  inspection from gdb works (T11), with the caveat that per-CPU banked
  distributor state is CPU 0's.
- Python peripherals' `read`/`write` run for gdb memory accesses on the
  main loop (D4) with `attrs.debug=True` on Arm (O13, O27): a
  side-effecting register (FIFO pop, clear-on-read) should check
  `attrs.debug`.  Document in `python-peripheral-api.md`.
- One stub per process (O7) matches D1; no new mutable global is
  needed.  QEMU's HMP `gdbserver` would replace a running stub, so
  pyqemu refuses a machine launched with `gdb=` and a second
  `start_gdb()` with `MachineError` before sending HMP.  In a spawned
  child `start_gdb()` starts the stub over QMP `human-monitor-command`;
  a CPU-less child fails in HMP (reported as `MachineError` with the
  QEMU error text).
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
  inspection is guarded (U407, O18; T11).  Putting the two A7s in one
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
| T8 lockstep stall | stopped peer makes `run_until(timeout)` raise; continue recovers (documents section 3). Prerequisites in the build: protobuf runtime (`./pyvenv/bin/meson compile -C . pyvenv_pyqemu_group`) and the link schema (`ninja -C <build> pyqemu-link-schema`, or run `meson test` without `--no-rebuild`); with both, the two tests RUN and pass (O36) |
| T9 teardown | close with a client attached: client gets `W`/EOF; no orphan child; one ASan run |
| T10 failure | port in use → `LaunchError`; malformed endpoint → `ValueError` before launch |
| T11 GICD read (after U407) | 2-CPU DK2 GICD `m` read over RSP: TYPER `(7, 2 CPUs)`, IIDR `0x043b`, CTLR `0`; the guard's warning `gic_get_current_cpu: no current CPU` appears exactly once in the child's stderr; no crash (`test_gicd_gdb_read`). `check_output()` finds no sanitizer report, but this worktree has `b_sanitize = []` so that check is vacuous here; it only bites on an ASan/UBSan build |
| GD8 automated | static non-PIE marker program (A32 words at fixed VA) with the condition in the program (`cmp r1, #0x5a`): `Z0` on the marker does not fire while r1 is 0 (interrupt ends in a non-`T05` stop, PC not the marker, r4 0), then `P` sets r1=0x5a and the next continue stops at the marker (`T05`, PC equal to it) (`test_marker_va_breakpoint`). MMU is off, so VA equals PA; the full Linux VA route (kernel `vmlinux` symbols, a loaded static ELF, an Arm gdb) is manual (below) |
| T12 clusters, no gdb | two clusters of different CPU types in one instance: each CPU's `cluster_index` = its cluster id (read back via QOM/test hook), both execute their own blob; empty cluster and duplicate/out-of-range id refused before QEMU |
| T13 cluster inferiors | the T12 machine over RSP: `vAttach;2`, `qfThreadInfo` lists `p1.*` and `p2.*`; `ThreadExtraInfo` names type and path (O9); a breakpoint in cluster 2 reports a `p2.` thread |
| GD1 follow-up `start_gdb()` | spawned `gdb=False` child: default TCP loopback port 0 returns the bound port, `.gdb`/`.gdb_endpoint`, RSP connect/threads/PC; explicit `unix:` in a 0700 dir and `unix=True` (directory removed on close and on a CPU-less HMP failure); `chardev:NAME` with GD5 (0700, loopback, `allow_remote`), missing/no-such, non-socket, an open frontend (`chardev:busy`, PL011) and a closed frontend (virtserialport, `frontend-open` false, QOM walk refuses; child stays alive and a later start on another endpoint works); refusals `wait=True`, remote/`stdio`/raw, `False` (`TypeError`), second call, launched with `gdb=`, CPU-less (QEMU error surfaced, no stub), closed (`test_start_gdb_default`, `test_start_gdb_unix`, `test_start_gdb_chardev`, `test_start_gdb_closed_frontend`, `test_start_gdb_refusals`); with `PYQEMU_GDB` set a CPU-less machine raises `ValueError` naming `gdb=False` locally and `LaunchError` on spawn, while explicit `gdb=False` builds in both (`test_no_cpu_launcher_env`). A direct HMP `gdbserver chardev:NAME` bypass is not tested (it aborts QEMU; qemu:U505) |

Manual (needs `gdb-multiarch` or an Arm gdb; **not run** on this host,
O31): real gdb on the DK2 Linux boot (two threads, kernel breakpoint,
user test program marker per GD8), on the M0/M4 instance, a multi-target
session with both, and a two-cluster instance with two inferiors; record
commands and logs as evidence.  The GD8 Linux VA route still needs an
Arm gdb, the DK2 Linux boot and its `vmlinux` (not in this tree); the
command a future session runs once those exist is in
[`workflows/pyqemu-gdb.md`](../workflows/pyqemu-gdb.md) ("Connect gdb");
run it with `gdb-multiarch` (or `arm-none-eabi-gdb`) and keep the log.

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
  `--gdb`, a CPU-less pyqemu machine must pass `gdb=False`; the U328
  uplink child is a raw-QEMU process, not a pyqemu `Machine`, O39).
  Second review: `PYQEMU_GDB_WAIT` is read only with `PYQEMU_GDB`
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
**Not done at U490:** T11 (GICD read) was waiting for qemu:U407; the
manual real-gdb checks of section 7 were not run (no Arm gdb /
gdb-multiarch on this host, O31).  U488 has no note in this tree yet;
its gdb use is recorded here (section 6) and in
`stm32mp1-bringup.md` section 6.4.

### U490 follow-ups (qemu:U498, 2027-01-01)

Staged in `qemu-wt-u498`, branch `qemu/u498`, in
`tests/pyqemu/test_gdb.py` and `tests/pyqemu/gdb_rsp.py`:

- **T11 (`test_gicd_gdb_read`):** the 2-CPU synthetic-SVD DK2 IR
  (`stm32mp157c_dk2.machine_ir(stm32mp157_synth.svd(),
  strict_gates=False)`, `IRBuilder(..., warn=None)`) spawned with a
  `GdbEndpoint(tcp=('127.0.0.1', 0), wait=True)` endpoint; the RSP
  client reads `GIC_BASE+0x1000/4/8` with `m`.  Asserts TYPER low 5
  bits 7, `(typer >> 5) & 7 == 1`, IIDR `0x043b`, CTLR `0`, the child's
  stderr has `warning: gic_get_current_cpu: no current CPU` exactly
  once and exit code 0.  `check_output()` finds no sanitizer report,
  but this worktree has `b_sanitize = []`, so that assertion is vacuous
  here (it is a real check only on an ASan/UBSan build).  The test skips
  on a non-arm target (the DK2 IR is an arm-target machine).
  Confirmed by running: the A7's reset state is secure (O35), so the
  debug translation selects the CPU's `secure-memory` view; GICD is in
  the system memory both views show, and the read reaches it (TYPER
  etc. are the GIC's values, not zeroes).  The guard text is exactly
  `gic_get_current_cpu: no current CPU; using CPU 0`; the test matches
  the shared prefix (as U407's own test does).
- **GD8 automated route (`test_marker_va_breakpoint`):** a static,
  non-PIE marker program as hand-assembled A32 words at fixed address
  `CODE` (`cmp r1, #0x5a; beq marker; b start; nop; marker: add r4,
  r4, #1; b start`) written with `write_rom`; `Z0` on the marker
  (`CODE+0x10`); with r1 == 0 the program loops and the breakpoint
  does not fire (interrupt gives a non-`T05` stop, PC not the marker,
  r4 0); `RSPClient.set_register(1, 0x5a)` (new `P` helper) then the
  next continue stops with `T05` at the marker.  What this proves: the
  stub's `Z0` at a fixed address plus a program-side magic-register
  condition plus `P` register writes.  What it does **not** prove (and
  does not claim): the real DK2 Linux route.  The MMU is off at reset
  so VA == PA in the test, there is no `vmlinux`/kernel symbol and no
  loaded static ELF here; that route still needs an Arm gdb (O31), the
  DK2 Linux boot and its kernel symbols — manual/pending, see the
  command in `workflows/pyqemu-gdb.md` and the manual row in section 7.
- **Lockstep gdb tests and protobuf (items 4):** verified in the
  U498 build: after `./pyvenv/bin/meson compile -C . pyvenv_pyqemu_group`
  (installs `protobuf==7.37.0`) **and** generating the link schema
  (`ninja -C <build> pyqemu-link-schema`, i.e. plain `meson test`
  without `--no-rebuild`), `./run meson test --no-rebuild
  pyqemu-gdb-arm-softmmu` runs `test_lockstep_stall` and
  `test_lockstep_wait` and both PASS (not SKIP).  The earlier skip had
  two causes (O36): missing protobuf runtime, and `--no-rebuild`
  leaving `<build>/pyqemu/link/link_pb2.py` ungenerated ("does not
  exist; generate it with protoc").  Documented in the workflow.
- **Manual real Arm gdb session (item 2): manual/skipped.**  Cannot be
  run on this host: `/usr/bin/gdb` has no Arm support and there is no
  `gdb-multiarch` (O31); no package was installed.  A future session
  runs, from a build with an Arm-capable gdb:
  ```bash
  <build>/run python3 -m pyqemu --gdb tcp --gdb-wait dk2_linux.py
  gdb-multiarch -ex 'set architecture arm' \
      -ex 'target extended-remote 127.0.0.1:<port>' \
      -ex 'info threads' -ex 'file vmlinux' \
      -ex 'hbreak start_kernel' -ex 'continue'
  ```
  and for GD8, after the kernel is up: `file marker` (static, non-PIE),
  `break marker`, `set $r1 = 0x5a`, `continue`; in-guest `gdbserver`
  stays optional.  Evidence: none recorded (skipped, O31).

Facts confirmed or corrected at U498:

- O18 corrected: U407's guard is in tree (`ed39edd744`); the GICD gdb
  read no longer crashes (T11).
- O35 added (secure address space at reset; GICD reachable over RSP).
- O36 added (the two lockstep prerequisites).
- O37 added (`P` packet semantics, no conditional breakpoint in RSP).

### U498 items 5 and 6 (user decisions, 2027-01-01)

User sign-off 2027-01-01: (5) `SpawnedMachine.start_gdb(endpoint=None)`
with the shape in section 4 GD1 and the refusals below; (6) the
launcher `--gdb` default stays strict — a CPU-less pyqemu machine given
an endpoint raises the clear `ValueError` naming `gdb=False`, a CPU-less
helper passes `gdb=False` explicitly, no auto-skip.

- **`start_gdb()` (item 5):** `SpawnedMachine.start_gdb(endpoint=None)`
  in `pyqemu/board.py` accepts the `gdb=` grammar (`True`, `tcp:`,
  `unix:`, `chardev:`, `GdbEndpoint`); None is TCP `127.0.0.1` port 0
  (not `gdb_default()`).  It sends HMP `gdbserver <ep.device>` over QMP
  `human-monitor-command` (device string quoted for HMP), detects
  success from the reply and confirms the stub chardev in
  `query-chardev`; on failure raises `MachineError` with the QEMU error
  text (a non-empty HMP reply first, else the child's stderr tail).
  It returns the `GdbEndpoint`: bound TCP port / generated Unix path
  for those, and the chardev name only for `chardev:NAME` (`.gdb` is
  the `ChardevInfo` with its address).  `TypeError` for another type,
  including `False` (it means no endpoint at launch); `ValueError` for
  `wait=True`, the `gdb=` grammar refusals, a Unix path outside the
  user's 0700 directory or an existing non-socket, and a `chardev:`
  that is missing (`no such chardev`), not a socket server in
  `query-chardev`, has a frontend attached, or breaks GD5 unless
  `allow_remote=True`; `MachineError` for a closed machine, a child
  launched with `gdb=` or a second `start_gdb()`, and an HMP failure
  (CPU-less, port in use).
  Frontend check (Python-side only): `frontend-open` refuses a frontend
  that is attached **and open**; a recursive QOM walk of the child's
  string properties (`chardev`, `chardev0`..`chardev7`, `chrA`/`chrB`,
  `chrdev`, `serialN`, `parallel`, value equal to the chardev name)
  refuses an attached device frontend even when its `fe_is_open` is
  false (e.g. `virtserialport`).  A direct HMP `gdbserver
  chardev:NAME` bypass (not through `start_gdb()`) still reaches
  `gdbserver_start()` with `&error_abort` and aborts QEMU on an
  attached frontend; that is the accepted residual recorded as
  follow-up debt qemu:U505 (the local path's `pyqemu_board_gdb_start()`
  checks `chr->fe` directly, `pyqemu/qemu/pyqemu-board.c:2017`).
  `GdbEndpoint(unix=True)` resolves a fresh 0700 directory (under
  `PYQEMU_STATE_DIR`, fallback temp dir) and it is removed by
  `close()`/`_reap()` and on an HMP failure; the directory is stored on
  the machine before HMP, and live `_gdb` state is recorded before the
  `query-chardev` confirmation, so a partial failure still refuses a
  second start and `_reap` never leaves a stale directory.
  `Machine.local` is not extended; a child launched with `gdb=False`
  (e.g. under a launcher `--gdb` default) is the intended use.
- **Launcher `--gdb` and CPU-less machines (item 6):** verified by
  reading `pyqemu/link/uplink.py`: the U328 uplink child is a raw
  `qemu-system-* -M none` process (`EthUplink.argv()`), not a pyqemu
  `Machine`, so `PYQEMU_GDB` does not reach it (O39); no in-tree
  CPU-less pyqemu machine helper exists (the CPU-less machines are test
  fixtures).  The strict rule and the `gdb=False` escape are unchanged;
  `pyqemu/cli.py`, `patterns/high-level-api.md` and
  `workflows/pyqemu-gdb.md` now say "CPU-less pyqemu machine" and note
  that the U328 uplink child is unaffected.  New test
  `test_no_cpu_launcher_env` runs with `PYQEMU_GDB=tcp` and
  `PYQEMU_GDB_WAIT=1`: a CPU-less `Machine.local` raises `ValueError`
  naming `gdb=False`, `Machine.spawn` raises `LaunchError` naming it,
  and the same machine with explicit `gdb=False` builds in both.
- Tests added to `tests/pyqemu/test_gdb.py`: `test_start_gdb_default`,
  `test_start_gdb_unix`, `test_start_gdb_chardev`,
  `test_start_gdb_closed_frontend`, `test_start_gdb_refusals`,
  `test_no_cpu_launcher_env`.  The closed-frontend fixture is a
  `virtio-mmio` device with a `virtio-serial-device` and a
  `virtserialport` on its `virtio-serial-bus` (built with the generic
  `Device`/`Machine.attach`); its chardev has `frontend-open` false,
  `start_gdb('chardev:dbg')` raises `ValueError` from the QOM walk, the
  child stays alive, `gdb` stays None, and a later `start_gdb()` on a
  different endpoint succeeds and connects.  No C change is part of
  U498 and there is no direct-HMP abort test (the bypass aborts QEMU
  with the base gdbstub; qemu:U505).
- Facts added/corrected: O38 (HMP `gdbserver` failure text arrives in
  the `human-monitor-command` reply on this tree; stderr had only the
  `-mon` deprecation warning; `frontend-open` covers attached **and
  open**, the QOM walk covers attached closed; Python-side only, the
  direct-HMP bypass is follow-up qemu:U505), O39 (U328 uplink child is
  raw QEMU, not a pyqemu `Machine`).  Earlier wording that a CPU-less
  "helper" such as the U328 uplink child needs `gdb=False` under
  `--gdb` was wrong: the strict rule applies to CPU-less pyqemu
  machines only.
