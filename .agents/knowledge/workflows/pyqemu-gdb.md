# Debug a pyqemu machine with gdb

Store: qemu:U490 · Decision: qemu:D91 · Design: [`pyqemu-gdb`](../patterns/pyqemu-gdb.md)
· API: [`high-level-api`](../patterns/high-level-api.md) ("gdb endpoint", "Clusters").

## When to use

You want gdb (or another RSP client) on a pyqemu machine: one local
machine, several spawned instances, or one instance with several CPU
clusters.

## Facts to keep in mind

- One instance = one process = at most one gdb endpoint.  A second
  instance (`Machine.spawn`) is a second endpoint.
- In an instance, every CPU is a thread `p<pid>.<cpu_index+1>`.  Each
  `Machine.add_cluster()` is an inferior with pid `id + 1`; CPUs in no
  cluster form QEMU's default process, whose pid is the highest cluster
  pid + 1 (`gdb_create_default_process()`, `gdbstub/gdbstub.c`), i.e.
  pid 1 only when the machine has no cluster.  On connect only the
  first inferior (lowest pid) is attached.
- All-stop per instance: a stop (breakpoint, `Ctrl-C`, connect) stops
  every CPU of that instance, nothing else.  In lockstep its peers wait
  at the barrier; `Coordinator.run_until(t, timeout)` raises
  `TimeoutError` until the instance is continued.
- The endpoint is unauthenticated and equivalent to the QEMU monitor
  (`monitor <cmd>` runs HMP); under TCG it gives code execution in the
  QEMU process.  It binds loopback; a Unix socket must sit in a 0700
  directory.  `allow_remote=True` is a deliberate exposure.
- Memory reads from gdb reach device models on the main loop with
  `current_cpu == NULL` and `attrs.debug`.  On a 2-CPU `arm_gic` (the
  DK2), `qemu:U407`'s guard (commit `ed39edd744`) makes a main-loop
  GICD read warn once (`gic_get_current_cpu: no current CPU; using CPU
  0`) and fall back to CPU 0; it returns the distributor's reset values
  without crashing (T11).  Per-CPU banked distributor state read that
  way is CPU 0's.  The Arm CPU resets secure, so an RSP read uses its
  `secure-memory` view; the DK2 GIC is in the system memory both views
  show.

## Endpoints

```python
from pyqemu.board import Machine, GdbEndpoint

# local, a free loopback port, run until the debugger kills or the guest
# shuts down; the stub is served only inside m.run()
m = Machine.local('arm', build, cpus=2, gdb=True)
print(m.gdb.tcp)              # ('127.0.0.1', 40549)
m.run()

# spawned, stopped until gdb continues it (or p.qmp('cont'))
p = Machine.spawn('arm', 'board:build', cpus=2,
                  gdb=GdbEndpoint(tcp=('127.0.0.1', 0), wait=True))
print(p.gdb.tcp, p.gdb.connected)

# spawned without a stub, started after it runs (D91 follow-up,
# user-approved 2027-01-01): the way to combine with a launcher --gdb
p = Machine.spawn('arm', 'board:build', cpus=2, gdb=False)
ep = p.start_gdb()              # TCP 127.0.0.1, kernel-chosen port
# ep = p.start_gdb('unix:/run/user/1000/dbg/g.sock')   # 0700 directory
# ep = p.start_gdb('chardev:dbg')                     # build socket
print(ep, p.gdb)                # resolved endpoint and ChardevInfo

# a Unix socket: in a 0700 directory of yours, or unix=True for a fresh
# one under PYQEMU_STATE_DIR (removed when the machine is gone)
p = Machine.spawn('arm', 'board:build', gdb=GdbEndpoint(unix=True))
print(p.gdb.unix)
```

Strings: `gdb=True`, `'tcp:127.0.0.1:0'`, `'tcp:[::1]:1234'`,
`'unix:/run/user/1000/dbg/m.sock'`, `'chardev:NAME'` (a
`m.add_chardev(NAME, 'socket', ...)` made in build).  Refused before
QEMU: `'stdio'`, `'tcp::1234'`, `'none'`, option tails such as
`',server=on'`, a non-loopback host without `allow_remote`.

From the launcher, every machine without `gdb=` gets its own endpoint:

```bash
<build>/run python3 -m pyqemu --gdb tcp target.py          # port 0 each
<build>/run python3 -m pyqemu --gdb unix --gdb-wait target.py
```

The script prints `m.gdb` / `p.gdb` to tell you where to connect.

With `--gdb` set, **every** pyqemu `Machine` the script makes without
its own `gdb=` gets an endpoint, including helper machines.  QEMU
refuses a gdb stub on a machine without a CPU: a CPU-less pyqemu
machine must pass `gdb=False` explicitly (the rule is strict, no
auto-skip), or its launch fails with `ValueError`/`LaunchError` "the
machine has no CPU ... pass gdb=False".  Under `--gdb`, a spawned child
got with `gdb=False` can still start its stub later with
`SpawnedMachine.start_gdb()`.  The U328 host uplink child
(`pyqemu.link.uplink`) is a raw `qemu-system-* -M none` process, not a
pyqemu `Machine`; `PYQEMU_GDB` does not reach it, so it is unaffected.

## Connect gdb

Needs an Arm-capable gdb (`gdb-multiarch` or `arm-none-eabi-gdb`); the
host gdb here has no Arm support (O31), so the commands below are the
recipe, not a recorded session (manual check: not run, see U490
evidence).

```gdb
set architecture arm
target extended-remote 127.0.0.1:40549     # or a Unix path
info threads                                # 1.1, 1.2 = CPU0, CPU1
thread 2
x/4wx 0xc0000000
file vmlinux                                # kernel symbols
hbreak start_kernel
continue
```

Combined with the launcher `--gdb` default (the script prints `p.gdb`,
then an Arm-capable gdb connects):

```bash
<build>/run python3 -m pyqemu --gdb tcp script.py
gdb-multiarch -ex 'set architecture arm' \
    -ex 'target extended-remote 127.0.0.1:<port>' \
    -ex 'file vmlinux' -ex 'hbreak start_kernel' -ex 'continue'
```

GD8 manual Linux user-space recipe (needs the DK2 Linux boot, its
`vmlinux` and a static, non-PIE `marker` program; manual/pending, O31):

```gdb
file vmlinux
hbreak start_kernel
continue
# after the kernel is up:
file marker                 # static, non-PIE test program with a marker symbol
break marker                # VA breakpoint (matches any process at that VA)
set $r1 = 0x5a              # the magic register value the program tests
continue
```

Two clusters in one instance (inferiors 1 and 2):

```gdb
target extended-remote 127.0.0.1:40549
add-inferior
inferior 2
attach 2
set schedule-multiple on
info threads
```

Several instances in one gdb (GDB 10+ multi-target):

```gdb
target extended-remote 127.0.0.1:40549        # DK2
add-inferior -no-connection
inferior 2
target extended-remote /run/user/1000/dbg/m0.sock   # M0/M4 instance
file m0.elf
```

Linux user space (GD8): break on a VA in a static, non-PIE test
program's marker function, conditioned on a register value; a TCG
breakpoint matches any process at that address.  The automated route is
`test_gdb.py`'s `test_marker_va_breakpoint`: a hand-assembled A32 marker
program at a fixed address, `Z0` on the marker, the `r1 == 0x5a` test in
the program, `P` (the RSP client's `set_register`) to inject the magic
value; it shows both the hit and the no-hit case.  That test has the
MMU off (VA == PA) and no kernel symbols.  The real DK2 Linux route
(load the kernel, `file vmlinux`, break on a symbol, then the static
program's marker) needs an Arm-capable gdb, which this host lacks (O31):
it is manual/pending, not claimed by the automated test.

## Without gdb: the test client

`tests/pyqemu/gdb_rsp.py` is a minimal RSP client (`RSPClient.tcp`,
`.unix`, `handshake`, `threads`, `select`, `register`,
`set_register` (`P`), `read_memory`, `set_breakpoint`,
`resume('vCont;c')`, `wait_stop`, `interrupt`, `attach`).
`tests/pyqemu/test_gdb.py` uses it for every behaviour above.

Prerequisites for the lockstep (T8) cases, once per build:

```bash
cd <build>
./pyvenv/bin/meson compile -C . pyvenv_pyqemu_group   # protobuf runtime
ninja pyqemu-link-schema        # <build>/pyqemu/link/link_pb2.py (protoc)
```

Then run the gdb tests:

```bash
<build>/pyvenv/bin/python3 tests/pyqemu/test_gdb.py \
    --pkgdir <build>/pyqemu --gendir <build>
<build>/run meson test --suite pyqemu pyqemu-gdb-arm-softmmu
```

Without `pyvenv_pyqemu_group` (no protobuf runtime) and without the link
schema, the two T8 tests print `SKIP` with the missing piece named; with
both they run.  `meson test --no-rebuild` does not generate
`link_pb2.py`, so either run `ninja pyqemu-link-schema` first or let
meson build the test's declared dependency by omitting `--no-rebuild`.

## Pitfalls

- `Machine.gdb` and every wrapper need the BQL: a debugger thread in the
  same process must not use them while `m.run()` runs.
- Connecting stops the instance (QEMU pauses on attach); `continue`
  (or QMP `cont` for a spawned one) resumes it.
- With `wait=True` nothing runs until a continue: a lockstep
  `run_until` times out until then.
- `chardev:NAME` takes the chardev's own socket options; it must have
  no other frontend (a UART) — refused before QEMU.  The GD5 rules hold
  for it too: `add_chardev` refuses that chardev on a non-loopback host
  or in a directory that is not your 0700 one, and the stub start checks
  the result again, unless `GdbEndpoint(chardev=..., allow_remote=True)`.
- `SpawnedMachine.start_gdb()` refuses `wait=True` (the VM is already
  running; a connect pauses it), a child already launched with `gdb=`
  and a second call (`MachineError`, one stub per process).  Its
  `'stdio'`/raw/remote/GD5 checks and a `chardev:` with a frontend
  attached (`frontend-open` or a device's chardev property found by a
  QOM walk, even if its frontend is closed) are `ValueError` before
  HMP; a missing/non-socket chardev is `ValueError`; a CPU-less child
  or a port in use is `MachineError` carrying QEMU's error text.  These
  checks are Python-side only: a direct HMP `gdbserver chardev:NAME`
  bypass (not through `start_gdb()`) still aborts QEMU on an attached
  frontend — follow-up debt qemu:U505.
- A `GdbEndpoint` is immutable (`AttributeError` on assignment).  A Unix
  path with `,`, `=` or NUL is refused (QEMU would parse it as options).
- A `unix=True` directory is removed on close, on a failed launch and
  when a spawned child is reaped; a killed coordinator leaves it.
