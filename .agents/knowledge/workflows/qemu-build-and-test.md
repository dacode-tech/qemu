# QEMU build and test

## When to use

Before building, running any test, or claiming a code gate passed.

## Find the build tree

QEMU builds out of tree and a checkout may have several build
directories. Never assume `build/` exists or is current. A configured
tree contains `meson-info/`:

```bash
find . -maxdepth 2 -type d -name meson-info -printf '%h\n'
```

Choose the tree that matches the task (target list, sanitizer, debug
configuration). If none matches, configure one; do not silently reuse a
tree with a different target list.

```bash
mkdir -p build-<task>
cd build-<task>
../configure --target-list=<targets> [--enable-debug] [--enable-sanitizers]
```

Configure the narrow target list needed while iterating. A full build is
the final gate, not the inner loop.

## Build

```bash
ninja -C <build> <target>
```

For a final gate:

```bash
ninja -C <build>
```

## Style gate

Run checkpatch on the patch, not on the whole tree:

```bash
scripts/checkpatch.pl --no-signoff <patch>
```

Resolve every warning or explain why the warning is wrong for this
patch. checkpatch is not infallible around macros and generated code;
use judgment, but do not ignore a warning silently.

## Tests

Use the build tree's `Makefile` and `run` wrapper so its environment and
Python paths are active.

```bash
make -C <build> check-unit
make -C <build> check-qtest-<target>
make -C <build> check-functional-<target>
make -C <build> check-tcg-<target>
<build>/run meson test --suite <suite>
```

Choose the narrowest test that exercises the behaviour:

| Change | First test |
|---|---|
| Pure helper in `util/` | `check-unit`, or the specific unit binary |
| QOM object / device realize | `check-unit` plus the relevant qtest |
| Device MMIO / interrupt / reset | `check-qtest-<machine>` |
| CPU / TCG behaviour | `check-tcg-<target>` |
| Machine boot / CLI | `check-functional-<target>` |
| Python bindings | the prototype `test.py` or a new `python3 -m pytest` path |

A bug fix ships with a test that fails before the patch and passes
after. A lifetime, hotplug or reset change needs the teardown path, not
only the happy path.

## Sanitizers

For memory-lifetime, hotplug, reset, migration or Python/Cython
ownership work, configure a sanitizer build and run the narrow test:

```bash
mkdir -p build-asan
cd build-asan
../configure --target-list=<targets> --enable-sanitizers
ninja
make check-qtest-<target>
```

Report the exact sanitizer flag and result. A sanitizer build that did
not run is `skipped`, not `pass`.

## Local build trees

The main checkout has no build tree. The E4 trees live outside it:

| Tree | Source | State |
|---|---|---|
| `qemu-wt-u19-build` | `/media/2TB/mouse/qemu/qemu-wt-u19` | The E4 tree: branch `u18-devices` at `7f7866b471` (U18 delivery record; the extension was built at `12e445a5bf`), same ASan+UBSan arm-softmmu options, `python_bindings`+`pxdgen`, Python 3.14.4, pytest 9.2.0 in `pyvenv` (installed there; not a project dependency). U18 gates: `ninja pyqemu-arm-softmmu` rc=0, meson `pyqemu` 8/8 OK, pytest `test_highlevel.py`+`test_lowlevel.py` 24 passed under ASan/UBSan (2026-12-11); U20 example rc=0 (2026-12-11). |
| `qemu-u17-build` | `/media/2TB/mouse/qemu/qemu-u17` | U17 state: branch `u17-high-level` at `1c1e976d62`, same options, pytest 9.2.0 in `pyvenv`. U17 gates: `ninja pyqemu-arm-softmmu` rc=0, meson `pyqemu` 8/8 OK, pytest `test_highlevel.py`+`test_lowlevel.py` 13 passed (2026-12-10). `-O0` (old tree was `-O2`). Superseded by `qemu-wt-u19-build`; removable after the user agrees. |
| `qemu-u12-build` | `/media/2TB/mouse/qemu/qemu-u12` | 4.0 GB ASan+UBSan arm-softmmu, `python_bindings` and `pxdgen`, Python 3.14.4, pytest 9.2.0 in `pyvenv`. U16 evidence ran here: `./run meson test --suite pyqemu` 7/7 OK (2026-12-10). Older E3/E4 tree; removable after the user agrees. |

The `qemu-u12` checkout is branch `u16-m1-hook` @ `b8e0360381`,
fully merged into main. Its staged six-file U16 diff is byte-identical to
`7aee42e9b4`, and its `stash@{0}` is byte-identical to `3e2892b8fb`;
nothing there is unique. To inspect the old state: `git -C
/media/2TB/mouse/qemu/qemu-u12 status`, `git stash list`, `git show
7aee42e9b4`. The U16 code is in main; a return does not need that
worktree.

A build tree records its source path and is not portable between
checkouts. Keep the path or rebuild. Configure a fresh E4 tree with:

```bash
CYTHON=/media/2TB/mouse/qemu/toolchains/pxdgen-venv/bin/cython \
  ../configure --target-list=arm-softmmu --enable-debug \
    --enable-asan --enable-ubsan --enable-python-bindings \
    --enable-pxdgen --disable-docs \
    --pxdgen-libclang=/media/2TB/mouse/qemu/toolchains/llvm-23.1.7/lib \
    --pxdgen-program=/media/2TB/mouse/qemu/toolchains/pxdgen-venv/bin/pxdgen
```

## Rust components

If the change touches QEMU's Rust code:

```bash
make -C <build> clippy
make -C <build> rustfmt
```

## Command timeouts and pagers

Every long command runs under an explicit timeout, and no shell command
opens a pager or an unbounded wait:

```bash
timeout 300 ninja -C <build> 2>&1 | tail -40
timeout 120 ./run meson test --no-rebuild <target> 2>&1 | tail -40
timeout --kill-after=5s 120 <build>/pyvenv/bin/python3 \
    tests/pyqemu/<boot-test>.py --pkgdir <build>/pyqemu \
    --module qemu._qemu_arm --wait 60 --until '<milestone regex>' \
    --log /tmp/opencode/boot.log
```

- Size the timeout to the check. A quick boot or test milestone should
  be expected within tens of seconds to about a minute in emulation; do
  not start a fast boot check with `timeout 2400` or `--wait 2200`.
  When a check needs longer, use a non-sanitizer build or a proven
  faster icount timebase rather than stretching the wait.
- Watch the log: check `stat -c '%y %s' <log>` and the guest timestamps
  in it. If the last kernel timestamp or the file stops advancing, stop
  and inspect the machine/log instead of waiting out the timeout. A
  kernel oops is not a panic, and a stalled milestone is not progress.
- `less`, `more`, the `man` pager and `top` are never used in a shell
  command; read logs with `sed -n 'A,Bp'`, `tail`, `head` or `grep`.
  Write `git --no-pager ...` when output may be paged.
- Never write an unbounded loop such as
  `while pgrep -f "foo"; do sleep 15; done`: `pgrep -f` matches the
  loop's own command line, so it never exits. Use the command's own
  completion or a bounded loop with a deadline.
- A boot firmware test waits for a specific milestone line with a
  bounded `--wait`, not for one condition that may never match.
- Do not start several long boots or test runs concurrently: they
  compete for CPU and stretch each other's wall time. For long Linux
  exploration use a non-sanitizer build; keep the sanitizer test to
  bounded narrow milestones.
- Kill and clean up background test/QEMU processes before ending a
  task; aborting a wrapper must not leave a `qemu-system-*`/child
  process behind. The `timeout` command returns 124 on expiry — report
  that as a failure/timeout, not as a pass.

## Output discipline

Build and test output is long. Pipe it (`2>&1 | tail -c 5000`) and
report the command and its outcome. Never report a gate as passed
without having run it and seen it pass.

## References

- `docs/devel/testing/main.rst`
- `docs/devel/style.rst`
- `scripts/checkpatch.pl --help`
- `.agents/roles/_qemu.md`
- `.agents/knowledge/workflows/parallel-worktrees.md`