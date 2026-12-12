# U97 external-library mode harness (qemu:U97)

Local harness code for epic E2. It is not QEMU source, not pxdgen code
and not a U7 fixture (`run.py` does not pick it up). The recipe and the
D16 rule are in
[`.agents/knowledge/patterns/pxdgen-external-libraries.md`](../../../knowledge/patterns/pxdgen-external-libraries.md).

It checks the production library mode, `scripts/pxdgen-gen.py
--library glib-2.0 --spec scripts/pxdgen-glib-2.0.txt`, which Meson runs
as `custom_target('pxdgen-glib-2.0')` (output `pxd-glib-2.0.sha256`,
tree `<build>/pyqemu/glib-2.0`, part of `ninja pxdgen`).

- `run.sh OUT` generates the tree twice and compares the stamps and the
  file list (`expected-files.txt`). It runs `../u63/declcheck.py` with
  the spec's umbrellas, excludes and `--header` members, and checks
  three filter cases: an excluded header requested, a header the
  umbrellas do not reach, and a macro-only header (empty tree, allowed).
  It then cythonizes `stub.pyx` and `poison.pyx` against the glib tree
  and the common QEMU tree (`$B/pxd/common`, from `ninja pxdgen`;
  `$B/pxd/arm-softmmu` before D30/U158), and compiles each with
  `ccstub.py`. That is the full `qom/object.c` (libqom) compile command
  of the build, `-Werror` included, plus `-include qemu/osdep.h` and the
  Python include dir.
- `stub.pyx` cimports every module of the tree and passes the QEMU
  `GSList` from `qom.object.object_class_get_list` to the tree's
  `g_slist_length` (the qemu-old `MachineClass` listing). It calls only
  names that are available in glib 2.66 and not poisoned. It must
  compile.
- `poison.pyx` calls `g_slist_sort` (poisoned in
  `include/glib-compat.h`) and `g_ptr_array_new_null_terminated` (glib
  2.74). Cython accepts both calls, and the C compile must reject them:
  the poison is an error on its own, the post-2.66 call is a deprecation
  warning made fatal by the build's `-Werror`. This is the D16
  consumer-side floor.

Nothing is written to the pxdgen fork, the sources or the build tree.
Outputs go only to `OUT`.

## Header set

The member list in `scripts/pxdgen-glib-2.0.txt` is derived from the
qemu-old Cython code (`/media/2TB/mouse/qemu/qemu-old/python/pyqemu`),
not from the full umbrella reach (80 pxds in U63):

| Header | Used for |
|---|---|
| `glib/gslist.h` | `glib/gslist.pxi`: `cimport glib.gslist` and the `g_slist_*` calls of the `GSList` wrapper; `qemu.pyx` lists machine classes through `object_class_get_list` → `GSList` |
| `glib/gtypes.h` | the types `gslist.pxi` cimports: `gpointer`, `gconstpointer`, `gint`, `guint`, `GCompareFunc`, `GCompareDataFunc`, plus `gboolean`, `GDestroyNotify` |
| `glib/glist.h`, `glib/gqueue.h`, `glib/ghash.h`, `glib/garray.h`, `glib/gmain.h` | the glib types that the generated QEMU pxds (`pxd/common` plus `pxd/target-arm`; `pxd/arm-softmmu` before D30/U158) declare and pass around: `GList`, `GQueue`, `GHashTable`/`GHashTableIter`, `GArray`/`GPtrArray`/`GByteArray`, `GMainContext`/`GSource`/`GSourceFunc`/`GIOCondition` |
| `gmodule.h` | always generated (the tree is the library set); only linking libgmodule follows `gmodule.found()` |

The qemu-old `qemu/` tree was generated from all of `include/`. Its
glib references (`# F:` comments) name the same headers most often:
gslist, glist and gqueue (about 1060 each), then garray, gtypes, gmain
and ghash. It also reaches gstring, gtree, glibconfig, gmappedfile,
grand, gpoll, gstrfuncs, gquark and gio's giotypes through headers that
are not in the current manifest (`scripts/pxdgen-headers.txt`), so
those are left out.

Under D15 each pxd re-declares what it uses, so no member cimports
another file of the tree. `glibconfig.pxd` is therefore not required.
The library mode still follows any cimport into the tree. The umbrellas
are `glib.h` and `gmodule.h`, which reach every member. The U12
consumer adds a header (and, if needed, an umbrella) when the bindings
use more of glib.

## Rerun

Run from the worktree root. `B` must be a configured
`-Dpxdgen=enabled` build whose source directory is this worktree, with
`ninja pxdgen` already run (the stub needs `$B/pxd/common`). `OUT`
must not exist.

```sh
B=/media/2TB/mouse/qemu/qemu-u97-build \
T=/media/2TB/mouse/qemu/toolchains/llvm-23.1.7 \
V=/media/2TB/mouse/qemu/toolchains/pxdgen-venv \
sh .agents/tests/pxdgen/u97/run.sh $(mktemp -u /tmp/opencode/u97-run.XXXX)
```

Expected output with fork `0adfa56`, clang 23.1.7, glib 2.88.0, Cython
3.3.2 and gcc 15.2.0. The exit status is 0.

```text
PASS gen a
PASS gen b
PASS stamp repeat-identical
PASS file list
stamp: e0ec7a763bba31e7ca56894e91d48b021059615caf1a677c47c6f547dc7feccb  -
declcheck: 8 pxd files, 419 expected declarations, 0 missing, 0 unexpected functions
PASS declcheck
PASS excluded header rejected
PASS unreached header rejected
PASS macro-only header allowed, empty tree
PASS cython stub
PASS cython poison
PASS cc stub (osdep)
PASS cc poison rejected (poisoned + post-2.66)
run.sh: 0 failed
```

The stamp is the sha256 of `pxd-glib-2.0.sha256`. It equals the
`ninja pxdgen` stamp of the same build. The eight pxds are
byte-identical to the same files of the U63 80-pxd tree (`genext.py`,
stamp `c80b52e1...`), which still reproduces after this change.
