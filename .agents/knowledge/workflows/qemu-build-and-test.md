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

## Rust components

If the change touches QEMU's Rust code:

```bash
make -C <build> clippy
make -C <build> rustfmt
```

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