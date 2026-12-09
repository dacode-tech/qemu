# U63 external-library tree prototype (qemu:U63)

Local harness code for epic E2. It is not QEMU source, not pxdgen code
and not a U7 fixture: `run.py` does not pick it up. The design and the
evidence are in
[`.agents/knowledge/patterns/pxdgen-external-libraries.md`](../../../knowledge/patterns/pxdgen-external-libraries.md).

- `genext.py` generates the glib tree with the umbrella-prefix batch.
  It is the prototype of the library mode proposed for
  `scripts/pxdgen-gen.py`, and it imports that script.
- `declcheck.py` checks the tree against a single libclang parse of
  each umbrella in its real context. Every named declaration must be in
  its file's pxd, and the pxd must declare no unexpected function.
  `--header` (added by U97, repeatable) limits the expected files to
  those members, for the library mode's filtered tree. Without it the
  check is unchanged.

Neither script writes to the pxdgen fork, the QEMU sources or the build
tree. Outputs go only to the directories you pass in.

## Rerun

Run from the QEMU worktree root. `SRC` must be the source directory of
the configured build `B`, because `compile_commands.json` paths are
resolved against it. Use a fresh output directory on every run. Two
runs that share an output or scratch directory race and corrupt each
other, so do not run them concurrently.

```sh
T=/media/2TB/mouse/qemu/toolchains/llvm-23.1.7
V=/media/2TB/mouse/qemu/toolchains/pxdgen-venv
SRC=/media/2TB/mouse/qemu/qemu
B=/media/2TB/mouse/qemu/qemu-u79-build
OUT=$(mktemp -d /tmp/opencode/u63-glib.XXXX)
UMB="--umbrella glib.h --umbrella glib/gstdio.h --umbrella glib/gprintf.h
     --umbrella glib-unix.h --umbrella gmodule.h
     --exclude glib/glib-autocleanups.h"

PYTHONHASHSEED=0 $V/bin/python .agents/tests/pxdgen/u63/genext.py \
  --scriptroot . --src $SRC --build $B --libclang $T/lib \
  --pxdgen $V/bin/pxdgen $UMB --define __GLIB_H_INSIDE__ \
  --output-dir $OUT/pyqemu/glib-2.0 --stamp $OUT/glib-2.0.sha256 -j 8

$V/bin/python .agents/tests/pxdgen/u63/declcheck.py \
  --scriptroot . --src $SRC --build $B --libclang $T/lib $UMB \
  --tree $OUT/pyqemu/glib-2.0
```

Expected with the pins in the note (fork `0adfa56`, clang 23.1.7,
glib 2.88.0): `genext.py` exits 0, reports 0 clang errors and writes
80 pxds. `declcheck.py` prints `80 pxd files, 2247 expected
declarations, 0 missing, 0 unexpected functions` and exits 0.

`genext.py` prints a `FAIL` line and exits 1 if any header has a clang
error. A header with no declarations is reported as `EMPTY` and
allowed.
