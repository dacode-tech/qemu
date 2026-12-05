# qemu-old pyqemu prototype

Analysis for store node `qemu:U1` (epic `qemu:E1`). I only read the reference trees. Scratch output went to `/tmp/opencode/u1`. "Read" means I inspected the source. "Ran" means I executed it on this host on 2026-12-05.

## Overview

- **Location.** The tree is `/media/2TB/mouse/qemu/qemu-old/python/pyqemu`, inside the qemu-old git repo.
  - The repo HEAD is `9ec25240c4` "GSList", dated 2025-02-11, `VERSION` 9.2.50.
  - It is based on upstream merge `d922088eb4`, dated 2025-02-03.
  - The current checkout `1774f2209b` (11.1.93) is **17087 commits** later (`git rev-list --count d922088eb4..HEAD`).
- **What git tracks.** Only 8 files: `README.md`, `meson.build`, `setup.py`, `gen.sh`, `qemu.pyx`, `test.py`, `.gitignore` and `glib-2.0/glib/gslist.pxi`.
  - These are untracked: the generated trees (`qemu/`, `qemu-prev/`, `ffi/`, `ffi-prev/`, the rest of `glib-2.0/`), `qom/object.pxi`, the crash logs, the profiling data, `test.pyx` and `aa.c`.
- **Original location.** It was built and generated at `/home/mouse/RPM/clm10k/renode/qemu/python/pyqemu`. That absolute path is baked into:
  - `.venv/pyvenv.cfg` and the `.venv/bin/pxdgen` shebang;
  - the site-packages symlinks `pxdgen` and `qemu.cpython-312-x86_64-linux-gnu.so`;
  - 268 generated `.pxd` files under `qemu/`.
- **What it is.** A single Cython extension module named `qemu`, statically linking about 16 QEMU archives for arm-softmmu. It exposes:
  - a `qemu_main()` subsystem-init smoke path that lists machine classes;
  - a libffi-based `object_new_with_props` wrapper;
  - `object_get_root`.
- **What it is not.** It creates no machine, runs no main loop, starts no CPU and has no Python peripheral or callback from QEMU into Python.
- **Toolchain in `.venv`** (`.venv/lib/python3.12/site-packages/*.dist-info`):
  - Cython 3.0.11, cysignals 1.12.3, libclang Python bindings 17.0.6;
  - pxdgen 1.1.1, an entry-point stub whose package symlinks to the modified pxdgen tree;
  - the venv's `python3` is a symlink to `/usr/bin/python3`, which is now **3.14.4**. The venv was created with 3.12.3.

## Build and module path

### pxdgen invocations (README)

- **Main QEMU command:** `README.md:39-70`, and the same command as a script in `gen.sh:1-31`.
  - Search paths: `-P../.. -P../../build -P../../include`.
  - `$(pkg-config glib-2.0 --cflags) $(pkg-config pixman-1 --cflags)`.
  - `-ipthread.h`, then `-i<hdr>` for every `#include` in `../../rust/wrapper.h`, extracted with awk.
  - `-I../../host/include/generic -I../../target/arm -I../../tcg/arm -I../../linux-headers`.
  - `-o qemu -v -r -p ../..`.
  - `-w '../../include/**' -w '../../build/**' -w '../../trace/**'`.
  - Defines: `-D_GNU_SOURCE -D_FILE_OFFSET_BITS=64 -D_LARGEFILE_SOURCE -D_DEFAULT_SOURCE -D_XOPEN_SOURCE=600 -DNCURSES_WIDECHAR=1 -D_REENTRANT -DSTRUCT_IOVEC_DEFINED -DCOMPILING_PER_TARGET -DCONFIG_TARGET='"arm-softmmu-config-target.h"' -DCONFIG_DEVICES='"arm-softmmu-config-devices.h"'`.
  - Input: `$1`.
- **gen.sh differs from the README** in two ways: it adds `-icpu.h` (`gen.sh:14`) and it passes `$@` instead of `$1` (`gen.sh:31`). The README copy is not exactly the command that ran.
- **Flag meanings** come from `/media/2TB/mouse/qemu/pxdgen/scripts/_pxdgen.py:336-380`:

  | Flag | Meaning |
  |---|---|
  | `-P` | project search path |
  | `-w` | whitelist for recursive mode |
  | `-r` | recursive |
  | `-p` | relpath |
  | `-i` | clang `-include` |
  | `-x c` | language |

- **Header generation steps** (`README.md:72-90`):
  - `./gen.sh ../../include`
  - `./gen.sh ../../build/qapi`
  - `./gen.sh ../../trace/control.h`
  - `pxdgen -x c -o ffi -P/usr/include/x86_64-linux-gnu/ -w '/usr/include/x86_64-linux-gnu/ffi*' /usr/include/x86_64-linux-gnu/ffi.h`
  - the same command with `-DLIBFFI_H` on `ffitarget.h`
  - `pxdgen -v -o glib-2.0 -x c $(pkg-config glib-2.0 --cflags) -P/usr/include/glib-2.0/ -P/usr/lib/x86_64-linux-gnu/glib-2.0/include -w ... -D__GLIB_H_INSIDE__ /usr/include/glib-2.0/glib/`
- **Assumptions behind these commands.** Nothing pins a pxdgen or QEMU revision.
  - The working directory must be `qemu-old/python/pyqemu`.
  - A configured QEMU build must exist at `../../build`, providing `config-host.h`, `qapi/`, `trace/` and `arm-softmmu-config-*.h`. **It does not exist any more** (`ls ../../build`: no such directory).
  - The target is hard-wired to arm-softmmu.
  - The host is assumed to be x86_64 Debian/Ubuntu with multiarch paths.
  - `-I../../tcg/arm` is the TCG **host** backend directory for a 32-bit ARM host, not the target. That is wrong on x86_64, and the directory has since been removed upstream (`581b722144`).
- **Which pxdgen generated `qemu/`.** It matches the modified pxdgen at commit `246b7af` "Use forward decl instead of imports" (2025-02-07 11:17). The `qemu/` files are timestamped 2025-02-07 11:1x and contain the `# F:` debug comments that this commit emits.
  - The only uncommitted change in the pxdgen tree comments out that emitter (`src/pxdgen/cursors.py:121`; `git -C /media/2TB/mouse/qemu/pxdgen diff --stat`: 1 line).
  - `qemu-old/python/pxdgen` is byte-identical to `/media/2TB/mouse/qemu/pxdgen` (`diff -rq` was empty, excluding `.git`).

### Build integration

- **`meson.build` is not a build file in practice.** It is a 17-line paste fragment (`meson.build:1-17`, also pasted under the README TODO). It refers to the undefined names `example_dep` and `qemu_libs` and calls `meson.add_dist_script('python3','setup.py','build_ext', env: QEMU_LIBDIRS/QEMU_LIBNAMES)`.
  - The top-level `meson.build` never includes it: `rg -n "pyqemu|cython|CONFIG_PYTHON" meson.build` finds only the dependency detection.
- **The real build is `setup.py`:**
  - `EXT_DIR="qemu"` and `QEMU_SRC=../../` (`setup.py:8,11`);
  - hard-coded include directories (`setup.py:13-24`) and defines (`setup.py:26-38`);
  - every header listed in `rust/wrapper.h` (15 includes, `qemu-old/rust/wrapper.h:50-64`) is force-included with `-include`, preceded by `pthread.h` (`setup.py:96-107,133`). This reproduces QEMU's rule that `qemu/osdep.h` comes first;
  - extra compile arguments `-pg -Wno-sign-compare -UNDEBUG` (`setup.py:133`);
  - library directories `../../build` plus `subprojects/libvduse` and `subprojects/libvhost-user` (`setup.py:136`);
  - link order (`setup.py:138`):
    - `-Wl,--whole-archive` with authz, block, blockdev, crypto, io, migration, qom, qemu-arm-softmmu, hwcore, chardev, event-loop-base and qmp (`setup.py:81-94`);
    - then `--no-whole-archive` with common, qemuutil, vduse and vhost-user (`setup.py:74-79`);
    - then 31 system libraries, from gtk-3 and SDL2 to brlapi and capstone (`setup.py:40-72`);
  - `cythonize(annotate=True, include_path=["qemu","ffi","glib-2.0"], language_level=3, gdb_debug=True)` (`setup.py:142-154`).
- **How the include path works.** `cimport qom.object` resolves to `qemu/qom/object.pxd`, and `cimport qemu.error_report` resolves to `qemu/qemu/error_report.pxd`.
- **Build command.** `.venv/bin/python3 setup.py build_ext` is the command recorded by strace in `log`. It produces:
  - `build/lib.linux-x86_64-cpython-312/qemu.cpython-312-x86_64-linux-gnu.so`, 95 MB, built 2025-02-11 16:16;
  - a manual symlink to it at `./qemu.cpython-312-x86_64-linux-gnu.so`, plus a second symlink in venv site-packages.
- **Import.** Run `import qemu` from the pyqemu directory, or embed with `aa.c:1-8`: `Py_Initialize(); PyRun_SimpleString("import qemu; qemu.qemu_main()")`.
- **QEMU-side build changes** (`git -C qemu-old diff d922088eb4 HEAD -- . ':!python/pyqemu'`; 8 files, +109/-20):
  - **PIC archives built by default:** `pic: true` and `build_by_default: true` on qom, event-loop-base, qemuutil, authz, crypto, io, migration, block, blockdev, qmp, chardev, hwcore, common and `qemu-<target>`. Also `pic: true` on `gdb_system`, `tcg_user`, `tcg_system`, libvduse and libvhost-user.
  - **New options:** `python` and `cython` feature options (`meson_options.txt`, `scripts/meson-buildoptions.sh`); python3-embed and Cython ≥0.29 detection; `CONFIG_PYTHON`. Nothing consumes `CONFIG_PYTHON`.
  - **Hacks not to carry:**
    - global `-pg` in `qemu_common_flags` and `qemu_ldflags`;
    - `qemu_common_flags += ['-fPIC'] + qemu_common_flags` duplicates every flag (`qemu-old/meson.build:444`);
    - `hw/remote/meson.build` builds `vfio-user-obj-stub.c` in **both** branches, a link workaround;
    - a commented-out `shared_library('qemu-'+target)` attempt.

## Cython, ownership and GIL

### API surface wrapped (`qemu.pyx`)

- **Init sequence** in `qemu_main` (`qemu.pyx:263-300`):
  `error_init` → `qemu_init_exec_dir` → `os_setup_limits` → `qemu_init_arch_modules` → `qemu_init_subsystems` → `trace_init_backends` / `trace_init_file` → `qemu_init_main_loop(&error_fatal)` → `cpu_timers_init`.
  - `qemu_init_subsystems` already performs `module_call_init(MODULE_INIT_TRACE/QOM/MIGRATION)` (`qemu-old/system/runstate.c:863,871-872`) and `monitor_init_globals`, as the uftrace output in `mod.log` shows.
  - The explicit `module_call_init` lines are commented out (`qemu.pyx:275-278`).
- **Machine listing:** `object_class_get_list("machine", false)` wrapped as `GSList(MachineClass)`, reading `name`, `alias` and `desc` (`qemu.pyx:236-261,288-292`).
- **Object creation:** `object_new_with_props` called through libffi (`qemu.pyx:145-224`), with a Python wrapper `create_qemu_object(typename, parent, id, error_type, **kw)` (`qemu.pyx:230-234`).
- **Other entry points:** `object_get_root` (`qemu.pyx:226-227`), `object_unref`, `error_get_pretty`/`error_free`, and the globals `error_abort`/`error_fatal`/`error_warn` (`qemu.pyx:107-131`).
- **Unused cimports:** `monitor.monitor`, `qemu.notify` and `qemu.module` (`qemu.pyx:11-27`).
- **`qemu/qom/object.pxi:1-4`** is a stub containing only `cdef class TestMe: pass`.
- **`qemu.h`** is Cython-generated. `cpdef public int qemu_main()` exports the symbol `int qemu_main(int __pyx_skip_dispatch)` (`qemu.h:31`).
  - QEMU itself declares `extern int (*qemu_main)(void)` (`qemu-old/include/qemu-main.h:21`). There is no link clash only because `system/main.c` is not in the linked archives; it is still a naming hazard.
  - Running Cython again produced an identical `qemu.h` (ran; see Commands).

### Ownership model

There is one implicit model: "every wrapper owns a reference". It is wrong in most of the places it is used.

- **`Object.__dealloc__` always unreferences** (`qemu.pyx:136-137`), with no owned/borrowed flag:
  - `object_get_root()` returns a borrowed static root (current tree `qom/object.c:1847-1856`). Each wrapper that dies unreferences the root, and `test.py:26` creates one.
  - `object_new_with_props` with a parent drops the creation reference after `add_child`, so the return value is borrowed (current tree `qom/object.c:842-846`). Python then unreferences it a second time.
- **`GSList.__dealloc__` calls `g_slist_free_full(head, _py_destroy_notify)`**, i.e. `Py_DECREF` on every element (`glib-2.0/glib/gslist.pxi:30-32,102-107`).
  - The list from `object_class_get_list` holds QOM-owned `ObjectClass*`, not `PyObject*`. The correct cleanup is `g_slist_free`.
  - `Py_DECREF` treats `ObjectClass::type` (`include/qom/object.h:133`) as `ob_refcnt` and decrements it, unless CPython 3.12's immortal check happens to skip it. This silently corrupts every machine class when `m` dies at the end of `qemu_main`.
  - **This is latent and still present at HEAD** (read, not run).
- **Other GSList defects:**
  - `GSList.__getitem__` calls `self.element_type.from_ptr`, which is a `cdef` staticmethod and not visible from Python, so it would raise `AttributeError` (`gslist.pxi:125-132`).
  - `sort()` calls `self._sort_callback`, which does not exist. The exception is swallowed, the comparator returns 0, and sort does nothing (`gslist.pxi:40-51,165-179`).
- **`FFIArgBuilder` owns its own copies** of argument strings and values and frees them in `__dealloc__` (`qemu.pyx:31-105`). That part is sound.
- **The libffi call is wrong in several ways** (`qemu.pyx:145-185`):
  - It uses `ffi_prep_cif` instead of `ffi_prep_cif_var` for a variadic callee (`qemu.pyx:164`). `ffi/ffi.pxd:105` already declares `_var`.
  - It omits the **NULL sentinel** that `G_GNUC_NULL_TERMINATED` requires (`include/qom/object.h:691-695`).
  - `args[3] = errp` passes the value of the `error_warn` global (NULL), not `&errp` (`qemu.pyx:178`). Every QEMU error is therefore dropped. `QemuError.__bool__` / `get_message` read `*(&error_warn)`, which stays NULL (`qemu-old/util/error.c:28-30`), and `free()` would write into the global.
  - `add_int` and `add_float` pass int32 and double where `object_set_propv` expects `const char *` values (`qemu.pyx:86-98`).
- **`QemuError('fatal')` is passed into `qemu_init_main_loop`** (`qemu.pyx:265,284`). On failure QEMU calls `exit()`, and no Python exception is ever raised.

### GIL discipline

- `qemu.pyx` has no `nogil` or `with nogil`. All QEMU calls run on the Python main thread with the GIL held.
- QEMU starts its own threads, for example `call_rcu_thread` (`mod.log` tail). None of them enter Python.
- `_py_destroy_notify` is `noexcept nogil` with `with gil` (`gslist.pxi:30-32`). `PyGILState_*` is declared but commented out in the comparator (`gslist.pxi:19-22,41,50`).
- QEMU never calls back into Python. There are no `MemoryRegionOps`, `class_init`, timers or notifiers, so the GIL/BQL ordering question has not yet been exercised.

### Error and signal handling

- cysignals `sig_on()`/`sig_off()` wrap only `object_class_get_list` (`qemu.pyx:288-290`), which turns a fault in that call into a `RuntimeError` / "ABORTED" path.
- The Python `SIGABRT` handler in `test.py:2-10` cannot stop C `abort()`, as its own comment admits. cysignals also installs C handlers when the module loads: "Found custom handler for signal 6 ... preinstalled" (`crash_o37fsq3z.log:88`).

## Test scenario

- **Script** (`test.py:1-26`):
  1. installs a SIGABRT handler;
  2. `import qemu`; `print(dir(qemu))`;
  3. `qemu.qemu_main()`: subsystem init, then prints every arm-softmmu machine name and description;
  4. `create_qemu_object('test', None, 'testid')`;
  5. `create_qemu_object('test', o1, 'testid2')`;
  6. prints `o1`, `o2` and `object_get_root()`.
- **What it proves.** Only that the module links and loads, that the in-process subsystem init works, and that QOM classes can be walked.
  - It asserts nothing.
  - No QOM type `test` exists, so `object_new_with_propv` returns NULL with "invalid object type" (`qemu-old/qom/object.c:820-824`). Because of the `errp` bug that message is lost, and `o1`/`o2` wrap NULL. The test passes vacuously, and the missing NULL sentinel is never reached.
- **What it skips or stubs.** It never calls `qemu_init` or vl option parsing, never creates a machine, never runs the main loop or a CPU, does no teardown, and never creates a second instance.
- **Run commands, as recorded:**
  - `.venv/bin/python3 test.py`; the crash log shows `python3 ./test.py`;
  - `uftrace record -P .venv/bin/python3 test.py` (`uftrace.data/info`, `exit_status:136`);
  - `cygdb . -- --args python3 test.py` (`README.md:102`);
  - `uftrace ./aa` (`README.md:110-111`).
- **Status on this host: not runnable.** I ran `ldd` on the module: 6 libraries are missing (capstone4, fdt, sndio, SDL2, SDL2_image, vdeplug).
  - The module is built for CPython 3.12 and the host has 3.14.
  - `python3 -B -c "import qemu"` from the tree imported the **`qemu/` .pxd directory as a namespace package** (`__file__` None), not the extension.
  - The name `qemu` also collides with qemu-old's own `python/qemu` package (QMP/machine).
- **Earlier experiment:** `test.pyx:1-36` mallocs a `QEnumLookup` wrapper. It is not in `setup.py`.

## Generated vs hand-fixed

| Tree | Origin | Evidence |
|---|---|---|
| `qemu/` (1403 .pxd, 8.4 MB) | Generated by pxdgen `246b7af` on 2025-02-07 11:1x. Forward-declaration style: `ctypedef struct X: pass`. | 1307 files at 11:1x (`find -printf %T`); 10440 `# F:` lines in 1147 files; 3386 `# ctypedef` comments, the generator's self-typedef output (`cursors.py:840`). |
| `qemu/trace/control.pxd` | Separate run at 11:59 | `./gen.sh ../../trace/control.h` (`README.md:76`) |
| `qemu/**/__init__.{pxd,py,pyx}` (94 empty files) + `qemu/__pycache__` | Hand or scripted packaging, 2025-02-08 13:0x | All size 0 |
| `qemu/hw/boards.pxd` | **Hand-fixed** on 2025-02-11 15:00 | Lines 6-7, `ctypedef uint64_t ram_addr_t` / `hwaddr`, appear before the first forward declaration with no `# F:` provenance line. The README TODO at `README.md:113-114` names the fix ("lack of hwaddr/ram_addr_t", "NVDIMMState type wrong name"). Whether NVDIMMState was changed cannot be proven without regenerating. |
| `qemu/qom/object.pxi` | Hand-written stub | `qemu/qom/object.pxi:1-4` |
| `qemu-prev/` (1309 .pxd) | Generated 2025-02-06 17:0x-17:1x by an older pxdgen | Cross-module `from qemu.typedefs cimport Error` style plus `cdef struct`. One file older (`hw/sd/sdcard_legacy.pxd`, 02-04). |
| `ffi/` | Generated 2025-02-07 11:1x | `README.md:78,80` |
| `ffi-prev/` | Generated 2025-02-04 by an older generator | Inline `ctypedef unsigned long size_t` and live `ctypedef ffi_abi ffi_abi` (`diff ffi-prev/ffi.pxd ffi/ffi.pxd`) |
| `glib-2.0/` (78 .pxd) | Generated 2025-02-08 22:0x | `README.md:82-89` |
| `glib-2.0/glib/gslist.pxi` | Hand-written; the only tracked file in that tree | Commit `9ec25240c4` |
| `qemu.c`, `qemu.h`, `*.html`, `cython_debug/` | Cython output (`annotate`, `gdb_debug`) | — |

- **Determinism.** The `# F:` hash values are Python `hash()` output: the same struct has `4453638828114259881` in `qemu/` and `-5951507466872812405` in `qemu-prev/`. The trees are not byte-reproducible.
- **Why the generator changed.** `less` (2025-02-06 11:53) is a cythonize log with **982** "Error compiling Cython file", mostly "'X' is not a type identifier": `Error` ×270, `Object` 72, `RAMBlock` 50, `DeviceState` 46, `hwaddr` 42, and so on. It uses the `cdef struct` style, i.e. an earlier generation. This motivated the forward-declaration change.
- **Other logs:**
  - `include.log` and `qapi.log`: pxdgen `-v` output for the `include/` and `build/qapi` runs.
  - `log`: strace of `setup.py build_ext`.
  - `emu.log`: uftrace of `qemu-system-arm -M ?`.
  - `mod.log`: uftrace of `./aa`.
  - `gmon.out`, `uftrace.data*`, `test.1.er/`: profiler output from the `-pg` build.

## Failures

1. **`cysignals_crash_logs/crash_o37fsq3z.log`** (2025-02-11 14:47)
   - **Symptom:** SIGABRT (`signo=6`, line 35) from `abort()` in `type_get_parent` (`qemu-old/qom/object.c:231`), under uftrace `mcount` frames. The stack is truncated.
   - **Cause:** the abort path prints "Type '%s' is missing its parent '%s'" (`qom/object.c:228-230`). Some QOM type's parent was not registered in the linked archive set, i.e. the static link was incomplete.
   - **Status:** probably fixed by `16b9535048` "Enable more libs" at 15:43 (meson `build_by_default` changes). That is inferred from timing; not re-run.
2. **`crash_2jf_gg_t.log`** (15:02) and **`crash_wjmii0fz.log`** (15:03)
   - **Symptom:** fault in `__pyx_pf_4qemu_12MachineClass_4name___get__` (`qemu.c:11402` / `11393` of that build), called from the `qemu_main` genexpr over the `GSList`. The signal number is not recorded. The handler is cysignals `sigdie`, because the getter runs **outside** `sig_on()`.
   - **Suspected cause:** an invalid `MachineClass.obj` produced by the iterator's pointer conversion in the pre-commit code.
   - **Status:** the committed history then shows `d50b8e3102` "Working GSList" (15:43) and `9ec25240c4` (16:17), which changed `from_ptr(obj: gpointer)` to `from_ptr(gpointer obj)` and `py_from_ptr` from `@staticmethod` to `@classmethod`. The `.so` was rebuilt at 16:16. Fixed per the commit title only; **not verified**.
3. **Latent and unfixed** (read): `GSList.__dealloc__` decrements references on `ObjectClass*`; `Object.__dealloc__` drops borrowed references; the `errp` value-versus-address bug; the missing varargs NULL sentinel and non-variadic CIF; `__getitem__`/`sort` broken. See the ownership section.
4. **Header compile status of the current `qemu/` tree** (ran Cython 3.0.11 into `/tmp`). Cython can stop at the first bad file, so the counts below are lower bounds.

   | `cimport` | Unique errors | Main missing types |
   |---|---|---|
   | `qemu.pyx`'s own cimport set | 0 | Output identical to the shipped `qemu.c` except the distutils metadata header (135 diff lines) |
   | `exec.memory` | 43 | `MemTxResult` 17, `hwaddr` 16, `ram_addr_t` 3, `rcu_head` |
   | `hw.core.cpu` | 20 | `vaddr`, `hwaddr`, `uintptr_t`, `sigjmp_buf` |
   | `hw.qdev_properties` | 7 | `ObjectProperty*`, `QEnumLookup` |
   | `block.aio` | 5 | — |
   | `hw.qdev_core` | 2 | `IRQState`, `Monitor` |
   | `hw.sysbus` | 2 | — |
   | `chardev.char` | 1 | `gboolean` |
   | `hw.irq`, `qemu.thread`, `qapi.qmp.qdict` | 0 | — |

   - **Pattern:** pxdgen forward-declares structs but not scalar, enum, function-pointer or glib typedefs that come from other headers.
   - **Consequence:** everything device-model-relevant (memory, qdev, sysbus, cpu) does not compile today.

## Reusable vs stale

### Reusable, as ideas or evidence rather than code

- **Init sequence and globals list.** The init knowledge in `README.md:3-10` and `qemu.pyx:267-285` still exists in the current tree, except `qemu_init_arch_modules`:

  | Function | Current location |
  |---|---|
  | `qemu_init_subsystems` | `include/system/system.h:27` |
  | `os_setup_limits` | `include/system/os-posix.h:54` |
  | `cpu_timers_init` | `include/system/cpu-timers.h:16` |
  | `qemu_init_main_loop(Error **)` | `include/qemu/main-loop.h:55` |
  | `qemu_init_exec_dir` | `include/qemu/cutils.h:248` |
  | `error_init` | `include/qemu/error-report.h:49` |
  | `trace_init_backends` / `trace_init_file` | `trace/control.h:134,143` |
  | `monitor_init_globals` | `include/monitor/monitor.h:25` |
  | `object_class_get_list` | `include/qom/object.h:1123` |
  | `MachineClass` `name`/`alias`/`desc` | `include/hw/core/boards.h:272-274` |

- **Multi-instance blockers** listed in `README.md:14-31` are still present (seeds for E7):
  - `util/module.c:39-42` (`init_type_list`, `modules_init_done`, `dso_init_list`);
  - `qom/object.c:85` (`type_table`, now file-static);
  - `qom/object.c:1849` (static `root`).
- **The module exports 25,428 dynamic symbols** (`nm -D --defined-only`), i.e. all of QEMU's internals with no visibility control.
  - Python's default `RTLD_LOCAL` would give two differently named modules separate copies of the globals.
  - One module cannot be loaded twice.
  - This is an E7 option to evaluate, not a decision.
- **Linking pattern:** PIC static archives plus `--whole-archive` into one extension, and `-include` of an osdep-first wrapper header. This must be re-derived, not copied (see the drift list).
- **E3 patterns worth keeping:** a thin `cdef class` around a pointer with a `from_ptr` constructor. It needs an explicit owned/borrowed flag and a lifetime anchor to the QOM owner.
- **E3/E4 test aid:** cysignals `sig_on`/`sig_off` as a debugging net. It cannot make QEMU state recoverable after an abort.
- **E4 pattern:** an element-typed GSList/GList adapter. It must take an element-ownership policy, and the default must be "QOM-owned, free nodes only".
- **Avoid in E3:** variadic QEMU APIs through libffi. Prefer `object_new_with_props_from_qdict` or a C shim.

### Stale: API/ABI drift against 1774f2209b

| Drift | Upstream change |
|---|---|
| `rust/wrapper.h` removed; now split into `rust/bindings/{util,qom,hwcore,chardev,migration,system}-sys/wrapper.h` | `1ae4ca0463` and later. Breaks `setup.py:96-107` and `gen.sh:9`. |
| `include/hw/boards.h` → `include/hw/core/boards.h` | `1942b61b74` |
| `include/exec/memory.h` → `include/system/memory.h` | `8be545ba5a` |
| `hw/sysbus.h` → `hw/core/sysbus.h` | — |
| `qemu_init_arch_modules()` removed, open-coded | `f2d4df439e`. Breaks `qemu.pyx:272` and `system/arch_init.pxd`. |
| `object_new_with_props` now asserts `parent != NULL && id != NULL` (`qom/object.c:739-740`); helper asserts both-or-neither (`qom/object.c:763-764`); `object_new_with_propv` takes `va_list` before `errp` | `23f3d3d3bb`, `4d6a50a96e`. `test.py:19` would now abort. |
| `tcg/arm` removed; x86 host backend is now `tcg/x86_64` | `581b722144` |
| meson now has `libsystem` / `libuser` (`meson.build:4136-4150`), `system_ss.add(authz, blockdev, chardev, crypto, io, qmp, audio)` (`:4133`), multi-target (`:4288`); `common` and `qemu-<target>` are still non-PIC and not built by default (`:4154-4159`, `:4463-4469`) | The `setup.py:74-94` library list would not link as written. |

- **Every generated tree must be regenerated:** `qemu/`, `qemu-prev/`, `ffi/`, `ffi-prev/` and `glib-2.0/`.
  - `qemu-prev/` and `ffi-prev/` are obsolete outright.
  - `ffi/` and `glib-2.0/` depend on host header versions (libffi-dev is now 3.5.2-4); the version at generation time is unknown.
  - Alternatives for the system-library bindings: regenerate per host, or hand-write minimal `.pxd` files (Cython already ships `libc` and `cpython`). This is a user decision for E2/E3.
- **Do not carry:** the `.so` and the venv (CPython 3.12, absolute paths), and the qemu-old meson hacks (`-pg`, duplicated flags, the vfio-user stub swap).

## Commands run

All paths are relative to `/media/2TB/mouse/qemu/qemu-old/python/pyqemu` unless noted.

- **Inspection:**
  - `ls -la`; `cat -n README.md meson.build setup.py gen.sh .gitignore qemu.h test.py test.pyx aa.c qemu.pyx qemu/qom/object.pxi glib-2.0/glib/gslist.pxi`
  - `find` counts and mtimes: `qemu` 1403 .pxd, `qemu-prev` 1309, `glib-2.0` 78; timestamp histograms as cited.
  - `rg --no-ignore -c "# F: " qemu` → 10440/1147; `rg --no-ignore -c "^\s*# ctypedef" qemu` → 3386/894; `rg --no-ignore -l /home/mouse/RPM/clm10k qemu | wc -l` → 268.
  - `diff` between the `qemu`/`qemu-prev` and `ffi`/`ffi-prev` pairs.
- **Git:**
  - `git -C ../.. log` / `ls-files` / `status --short` / `show 9ec25240c4` / `show d50b8e3102`
  - `git -C ../.. diff d922088eb4 HEAD -- . ':!python/pyqemu'` → 8 files, +109/-20
  - `git -C /media/2TB/mouse/qemu/pxdgen log` / `diff --stat`
  - `diff -rq ../pxdgen /media/2TB/mouse/qemu/pxdgen -x .git -x __pycache__` → empty
- **Crash logs and profiler output:**
  - `head` and `grep` on `cysignals_crash_logs/*.log`
  - `grep -n "uftrace stopped" -A12 mod.log`
  - `grep -A12 "^Error compiling" less | …` → 982 errors
- **Built module:**
  - `ldd build/lib*/qemu*.so` → 6 not found
  - `readelf -d` → 29 NEEDED, no RPATH
  - `nm -D --defined-only` → 25428 symbols, including `PyInit_qemu` and `qemu_main`
- **Import attempt** (from `/tmp/opencode/u1`): `PYTHONPATH=<tree> python3 -B -c "import qemu; print(qemu.__file__)"` → `None` (namespace package).
- **Cython regeneration** (from `/tmp/opencode/u1`):
  - `PYTHONPATH=.venv/lib/python3.12/site-packages python3 -B -m cython -3 -I qemu -I ffi -I glib-2.0 -I <site-packages> qemu.pyx -o /tmp/opencode/u1/qemu.c` → success
  - `diff qemu.c` → 135 lines of metadata only; `diff -q qemu.h` → identical
  - Per-module `cimport <m>` probes in `/tmp/opencode/u1` → error counts as tabled in Failures
- **Current tree** (`/media/2TB/mouse/qemu/qemu`):
  - `git log -1` → `1774f2209b`
  - `rg`/`sed` on `qom/object.c`, `include/qom/object.h`, `include/hw/core/boards.h`, `meson.build`, `util/module.c`
  - `git log --diff-filter=D` / `-S` for the drift commits listed above
- **Writes:** nothing was written to either tree. The only files I created are in `/tmp/opencode/u1`. The tree's `qemu.c` and `qemu.h` still carry their 2025-02-11 mtimes.

## Blocked

- **Running `test.py` or importing the module:** blocked. The host has CPython 3.14 and no 3.12, and 6 shared libraries are missing. Installing anything was out of scope.
- **Regenerating any `.pxd` tree to separate generator output from hand edits:** blocked. `qemu-old/build` (configured headers, qapi, trace, arm-softmmu config) is gone. Hand-fix attribution therefore rests on mtimes, the provenance comments and the README TODO.
- **Signal number of the two `MachineClass.name` crashes:** not recorded in the logs.
- **Open design forks for the user** (not decided here):
  - one extension versus several modules, or a subprocess per machine (E7);
  - regenerated versus hand-written glib/ffi `.pxd` files (E2/E3);
  - shims versus libffi for variadic QEMU APIs (E3);
  - how wrappers model owned versus borrowed QOM references (E3/E4).

---

## Build-system modifications in qemu-old (meson)

All the meson changes are committed in the fork's history. None of them are uncommitted. I did not modify or build anything. Line numbers refer to qemu-old `HEAD` (`9ec25240c4`) unless they are prefixed "current", which means the checkout at `1774f2209b`.

### Worktree state

- **Tracked files are clean.** `git -C /media/2TB/mouse/qemu/qemu-old status --short | grep -v '^??'` printed nothing. `git diff --stat` and `git diff --cached --stat` both printed nothing.
- **There are 99 untracked entries.** Outside `python/pyqemu/` they are:
  - `.cursorignore`, `FlameGraph/`, `aaa.svg`, `out.folded`, `out.perf`, `perf.data`
  - `python/pxdgen/`, `python/pytest/`
  - `subprojects/libblkio/`
  - None of these is a build file.
- **History is linear.** `git log --graph d922088eb4~1..HEAD` shows 23 commits stacked on upstream `d922088eb4` (2025-02-03); `merge-base --is-ancestor` confirms it.
  - The 2024 commits were rebased: their author dates are in 2024, but their committer date is 2025-02-04 14:50.
- **The orchestrator's finding is confirmed.** There are no tracked uncommitted diffs; every meson change lives in the commits below.

### Commits

Output of `git log d922088eb4..HEAD -- meson.build '*/meson.build' meson_options.txt scripts/meson-buildoptions.sh configure 'Kconfig*' scripts/ 'Makefile*' '*/Makefile*'`. It found exactly 7 commits. No commit touches `configure`, `Kconfig*`, any `Makefile*`, or `scripts/` other than `meson-buildoptions.sh`.

| Commit | Author date | Subject | Build files (+/−) |
|---|---|---|---|
| `4fc79be77a` | 2024-08-23 | Initial commit | `python/pyqemu/meson.build` +18 (the commit also adds `gen.py` and `setup.py`) |
| `60aa1e7ddc` | 2024-08-27 | Build cython | `meson.build` +64/−1, `meson_options.txt` +4, `scripts/meson-buildoptions.sh` +6, `subprojects/libvduse/meson.build` +1 |
| `a01bb8aaf2` | 2024-08-28 | WIP object | `meson.build` +2/−1 |
| `f09c048a50` | 2025-02-04 14:17 | WIP on python bindings | `python/pyqemu/meson.build` −1 (comment line only) |
| `93612136ff` | 2025-02-04 14:49 | Enable common.a | `meson.build` +1/−1 |
| `caf06fa0bb` | 2025-02-04 18:16 | QEMU: library building fix | `meson.build` +21/−11, `gdbstub/meson.build` +2/−1, `hw/remote/meson.build` +1/−1, `subprojects/libvhost-user/meson.build` +2/−1, `tcg/meson.build` +4/−2 |
| `16b9535048` | 2025-02-11 15:43 | Enable more libs | `meson.build` +9/−9 |

The net result is `git diff d922088eb4 HEAD -- . ':!python/pyqemu'`: 8 files, +109/−20.

### Change-by-change diff

**C1. Python/Cython feature options and detection** (`60aa1e7ddc`)

- Hunks:
  - `meson_options.txt:213-216`: `option('python', type : 'feature', value : 'auto', …)` and `option('cython', …)`.
  - `scripts/meson-buildoptions.sh:117,172,297-298` (+ the `--enable/--disable-python` pair): hand-edited help text and option parsing.
  - `meson.build:1595-1641`:
    - `python3 = dependency('python3', …)`;
    - prefers `dependency('python3-embed')`;
    - test-compiles `Py_Initialize()` with `-Werror`;
    - `cython = find_program('cython3','cython')`;
    - `cython_version.version_compare('<0.29')`.
  - `meson.build:2528`: `config_host_data.set('CONFIG_PYTHON', python3.found())`.
  - `meson.build:4614-4615`: summary entries for `python` and `cython`.
- **Nothing consumes any of it.** `rg CONFIG_PYTHON` (excluding build dirs and `python/pyqemu`) finds only the line that sets it. `get_option('python'/'cython')` is used only by this block. No target uses `python3` or `cython`.
- **It probes for the wrong thing.** `python3-embed` is what you need to embed an interpreter in QEMU. A Cython extension module needs the opposite: the non-embed Python dependency from the python module.
- **It duplicates existing machinery.** `meson.build:81` already has `python = import('python').find_installation()`.
- **The option name is ambiguous.** `configure` already has `--python=PYTHON` (`configure:660,893`).

**C2. `pic: true` on static archives**

| Commit | Archives |
|---|---|
| `60aa1e7ddc` | `qemuutil` (`meson.build:3747-3750`), `common` (`:4087-4092`), `qemu-<target>` (`:4301-4307`), `libvduse` (`subprojects/libvduse/meson.build:11-13`) |
| `a01bb8aaf2` | `qom` (`meson.build:3728-3731`) |
| `caf06fa0bb` | `event-loop-base` (`:3736-3739`), `authz` (`:3998-4001`), `crypto` (`:4007-4010`), `io` (`:4016-4020`), `migration` (`:4025-4027`), `block` (`:4033-4036`), `blockdev` (`:4042-4045`), `qmp` (`:4051-4054`), `chardev` (`:4059-4062`), `hwcore` (`:4068-4070`), `gdb_system` (`gdbstub/meson.build:25-28`), `tcg_user` and `tcg_system` (`tcg/meson.build:32-37,43-48`), `vhost-user` (`subprojects/libvhost-user/meson.build:14-18`) |

- **Why it is needed.** QEMU sets `default_options: [… 'b_staticpic=false', … 'b_pie=true']` (`meson.build:2-3`; the same in current `meson.build:2-3`). Static archives are therefore not built as PIC, and you cannot link them into a `.so` without it.
- **Upstream precedent.** QEMU already uses `pic: true` for module static libraries: current `meson.build:3800,3938,3992`.

**C3. `build_by_default: true` on archives**

- **Where:**
  - `60aa1e7ddc`: `qemu-<target>` (`:4308`).
  - `a01bb8aaf2`: `qom` (`:3731`).
  - `93612136ff`: `common` (`:4088`). Upstream's comment there says that archive is "never used directly (only through extract_objects)", so `libcommon.a` was never produced otherwise.
  - `caf06fa0bb`: `block`, `blockdev`, `qmp`.
  - `16b9535048`: `event-loop-base`, `authz`, `crypto`, `io`, `migration`, `chardev`, `hwcore`.
- **What it does.** It makes plain `ninja` produce the `.a` files that `setup.py` links by name with `-l…`, from outside meson (`setup.py:74-94,136-138`).
- **Untouched archives.**
  - `qemuutil` stays `build_by_default: false` (`:3748`). It is built anyway because executables `link_with` it.
  - `gdb_system`, `tcg_*` stay `false`. Their objects reach `libqemu-<target>.a` through `objects:` extraction.
- **Timing note.** `16b9535048` came right after the 14:47 "Type … missing its parent" abort (`crash_o37fsq3z.log`). The fix is plausibly related, perhaps stale or unbuilt archives, but that is a correlation, not proven.

**C4. Global `-fPIC` with duplicated flags** (commented in `60aa1e7ddc`, enabled in `caf06fa0bb`)

- Hunk: `meson.build:444`: `qemu_common_flags += ['-fPIC'] + qemu_common_flags`.
- **Effects:**
  - It appends `-fPIC` and then **a second copy of every common flag**, including `-pg` once C5 landed.
  - It applies only inside the `host_arch in ['i386','x86_64']` branch.
  - It hits every C object in the build, executables included.
  - On x86 it makes C2 redundant; on other hosts C2 is still required.

**C5. Profiling with `-pg`** (`16b9535048`)

- Hunks:
  - `meson.build:362-363`: `'-fno-strict-aliasing', '-fno-common', '-fwrapv', '-pg' ]`.
  - `meson.build:365`: `qemu_ldflags = ['-pg']`.
- This matches `-pg` in `setup.py:133,138` and the `gmon.out` / uftrace / `test.1.er` artifacts.

**C6. vfio-user server stub swap** (`caf06fa0bb`)

- Hunk: `hw/remote/meson.build:12-13`: `if_true: files('vfio-user-obj-stub.c'), if_false: files('vfio-user-obj-stub.c')`.
- **What it does.** It drops the real `vfio-user-obj.c` in both branches, so the code that needs the `libvfio-user` subproject (`meson.build:3456-3459`) never links into the extension.
- **Why it was there.** `vfio_user_server` defaults to `disabled` (`meson_options.txt:112`; current `:122`). It was only enabled because of the local configure choice; `subprojects/libvfio-user` is checked out. The swap also silently disables the feature in `qemu-system-*`.

**C7. Abandoned `shared_library('qemu-'+target)`** (`60aa1e7ddc`, commented out)

- Hunk: `meson.build:4293-4299`: `sources: arch_srcs + genh + common_ss.all_sources(), … c_args: c_args + ['-fPIC']`.
- **Why it would not have worked.** It would not have included the objects that come in through dependencies (`qom`, `authz`, …) or the extracted `system_ss` objects. Those reach the executable through `arch_deps` and `lib.extract_all_objects(recursive: true)` (`:4352`).

**C8. Dead scaffold `python/pyqemu/meson.build`** (`4fc79be77a`, `f09c048a50`)

- It is an 18-line `meson.add_dist_script('python3','setup.py','build_ext', env: …)` fragment.
- It references the undefined `example_dep` and `qemu_libs`.
- No `subdir('python…')` anywhere includes it.

### Needed vs hack

| Change | Classification | Note |
|---|---|---|
| C2 `pic: true` | **Genuine prerequisite** for any in-process `.so` | Required by `b_staticpic=false`. The `tcg_user`/`gdb_user` side is not needed for system emulation. |
| C3 `build_by_default` | **Link workaround** for an out-of-meson consumer | Not needed if the extension is a meson target, or if named ninja targets are built. |
| C1 options and detection | **Option plumbing**, not functional | Unused `CONFIG_PYTHON`; probes for embedding instead of an extension; duplicates `meson.build:81`. |
| C4 global `-fPIC` | **Hack** | Duplicates every flag; x86-only; redundant with C2. |
| C5 `-pg` | **Local instrumentation** | — |
| C6 vfio-user stub | **Link workaround** for a configure choice | The correct path is `--disable-vfio-user-server`. |
| C7 shared_library | **Abandoned experiment** | Only the idea, a `libqemu-<target>.so`, is relevant to E7. |
| C8 pyqemu meson fragment | **Dead scaffold** | — |

### Port to current QEMU

**Archive layout has changed.**

- **Still present** in current `meson.build`, still `build_by_default: false` with no `pic`:
  - `qom` (`:3805-3807`), `event-loop-base` (`:3812-3814`), `qemuutil` (`:3822-3825`);
  - `authz`, `crypto`, `io`, `migration`, `block`, `blockdev`, `qmp`, `chardev` (`:4054-4112`);
  - `hwcore` (`:4116-4117`), `common` (`:4154-4159`), `qemu-<target>` (`:4463-4469`).
- **New archives:**
  - `qemuaudio` (`:4122-4124`); `system_ss.add(…, audio)` (`:4133`).
  - `libuser` and `libsystem` (`:4136-4149`).
  - Per base architecture: `common_<arch>`, `system_<arch>` and `stubs_<arch>` (`:4180-4232`).
- **Gone:**
  - The `gdb_system`/`gdb_user` and `tcg_system`/`tcg_user` archives. Their sources now go into `user_ss`/`system_ss` (`gdbstub/meson.build:31,37`, `tcg/meson.build:30-31`).
- **Unchanged:**
  - The subprojects `vduse` (`subprojects/libvduse/meson.build:11`) and `vhost-user` (`subprojects/libvhost-user/meson.build:14,22`).
  - `hw/remote/meson.build:11-13`.

**What `libqemu-<target>.a` contains now** (from reading `meson.build`; not verified by a build):

- It contains extracted objects from `common` (`:4402`), `common_<arch>` (`:4407`), `libsystem` (`:4412`) and `system_<arch>` (`:4423`).
- Objects that arrive only through dependencies are **not** in it. They come via `arch_deps`; `lib_deps` keeps only compile flags and include paths (`:4455-4460`). That covers `qom`, `event-loop-base`, `authz`, `crypto`, `io`, `migration`, `block`, `blockdev`, `qmp`, `chardev`, `hwcore` and `qemuaudio`.
- The emulator also links `target_stubs` and, when Rust is enabled, `main_rs` (`:4478-4483,4515-4519`).
- **Consequence:** the link list in `setup.py:74-94` would have to be re-derived. It has no `qemuaudio` or `stubs_<arch>`, and it relies on `gdb`/`tcg` archives that no longer exist.

**Upstream now has a precedent for a non-emulator consumer.** `test-multi-target` links several targets' `extract_all_objects(recursive: true)` into one executable (current `meson.build:4561-4567`; `tests/unit/meson.build:221-229`; added by `8b395deb94`).
- It stubs `int (*qemu_main)(void);` (`tests/unit/test-multi-target.c:31`). This is the symbol that the prototype's `cpdef public int qemu_main` would collide with if `system/main.c`-like code were linked.
- It states: "QOM types can be initialized only once, so do it in a subprocess" (`:37-40`). That is upstream confirmation of the single-init constraint for E7.

**Option machinery:**

- `scripts/meson-buildoptions.sh:1` is now marked "generated by meson-buildoptions.py, do not edit!" and is regenerated by `make update-buildoptions` (`Makefile:131-132`).
- The hand edits from C1 must be regenerated from `meson_options.txt`, not copied. The current option pattern to follow is `rust` (`meson_options.txt:388-391`).
- Neither `python` nor `cython` exists as an option today.
- Python packaging is mkvenv-based (`configure:940-957`, `pyvenv/meson.build`, dependency groups in `pythondeps.toml:20-49`). Cython is not among them.
- `python/qemu/` (`machine`, `utils`) already owns the `qemu` package name.

**Toolchain:**

- The current tree requires `meson_version: '>=1.6.0'` (`meson.build:1`; vendored 1.12.0, `pythondeps.toml:22`). qemu-old required `>=1.5.0`.
- This is relevant because meson-native Cython / `extension_module` is now an option.

**Re-derive, do not copy.** Options for a Python-extension prerequisite today, for the user to choose between:

- **(a) Meson-native extension.**
  - `python.extension_module()` using the existing `python` object (`:81`), plus `add_languages('cython')`.
  - It would sit behind a new feature option, named so it does not clash with `configure --python=` and the `python/qemu` package.
  - It needs `pic: true` on every archive that feeds it: the dependency-object list above, plus `qemuutil`, `common`, `libsystem`, `common_/system_/stubs_<arch>`, `qemu-<target>` and the subprojects. Alternatively, switch `b_staticpic` when the option is enabled, which is a smaller diff but affects every static library.
  - No `build_by_default` change is needed.
- **(b) Out-of-tree `setup.py`.** Build explicit ninja targets instead of flipping `build_by_default`. It still needs PIC, and it would re-encode meson's link graph by hand.
- **(c) Meson-built `libqemu-<target>.so`** from `lib.extract_all_objects(recursive: true)` plus `arch_deps`, mirroring the emulator executable at `:4515-4519`.
  - The Cython module would link against it dynamically.
  - It makes symbol visibility controllable; the prototype exported 25,428 symbols.
  - This is an E7 interaction.
- **(d) Subprocess-per-machine.** No PIC is needed at all (E7/E8).

All four touch upstream-sensitive build files and are open decisions for the user. Under any of them:
- configure with `--disable-vfio-user-server`;
- consider `--disable-modules` (the default, `meson_options.txt:54`) so the `.so` does not need `@qemu.syms`/`@block.syms` export handling (`:4567`).

### Do not carry

- **C5:** `-pg` in `qemu_common_flags` / `qemu_ldflags` (`meson.build:363,365`), and in `setup.py:133,138`.
- **C4:** `qemu_common_flags += ['-fPIC'] + qemu_common_flags` (`meson.build:444`). It duplicates flags, is x86-only, and is superseded by targeted `pic: true` or `b_staticpic`.
- **C6:** the vfio-user stub in both branches (`hw/remote/meson.build:12`).
- **C3:** blanket `build_by_default: true`. It only serves an out-of-meson linker.
- **C1 as written:** `python3-embed` probing, the unused `CONFIG_PYTHON`, the hand-edited `meson-buildoptions.sh`, and the ambiguous option name `python`.
- **C7:** the commented-out `shared_library` (the idea only, not the code).
- **C8:** the `python/pyqemu/meson.build` fragment.
- `pic: true` on `tcg_user` / `gdb_user`. User-mode is out of scope, and those archives no longer exist.

### Commands run

- **Worktree:**
  - `git -C /media/2TB/mouse/qemu/qemu-old status --short` → 99 untracked, no tracked changes
  - `git diff --stat` → empty; `git diff --cached --stat` → empty
- **History:**
  - `git log --format='%h %ad %s' --date=iso d922088eb4..HEAD -- meson.build '*/meson.build' meson_options.txt scripts/meson-buildoptions.sh configure 'Kconfig*' scripts/ 'Makefile*' '*/Makefile*'` → the 7 commits above
  - `git log --graph --oneline d922088eb4~1..HEAD`; `git merge-base --is-ancestor d922088eb4 HEAD` → ancestor
- **Per commit:**
  - `git show --stat --format='%h | %s | author %ad | committer %cd' --date=iso <c>` for `4fc79be77a`, `60aa1e7ddc`, `a01bb8aaf2`, `f09c048a50`, `93612136ff`, `caf06fa0bb`, `16b9535048`
  - `git show 4fc79be77a -- python/pyqemu/meson.build`
  - `git show 60aa1e7ddc -- meson.build meson_options.txt scripts/meson-buildoptions.sh subprojects/libvduse/meson.build`
  - `git show a01bb8aaf2 -- meson.build`
  - `git show f09c048a50 -- python/pyqemu/meson.build`
  - `git show 93612136ff -- meson.build`
  - `git show caf06fa0bb -- '*meson.build'`
  - `git show 16b9535048`
- **qemu-old `HEAD` line lookups:**
  - `grep -n` for `pic: true`, `build_by_default: true`, `-pg`, `-fPIC`, `CONFIG_PYTHON` and option names in `meson.build`, `meson_options.txt`, `scripts/meson-buildoptions.sh`, `gdbstub`/`tcg`/`subprojects`/`hw/remote` `meson.build`
  - `rg CONFIG_PYTHON`; `sed -n 1,6p meson.build` (`b_staticpic=false`, `b_pie=true`, `meson_version`); `grep vfio_user_server meson_options.txt`
- **Current tree** (`/media/2TB/mouse/qemu/qemu`):
  - `grep -n "static_library(" meson.build`
  - `sed -n` on `meson.build` ranges 2-3, 436-470, 3795-3830, 3930-3994, 4116-4165, 4180-4240, 4285-4300, 4395-4500, 4505-4575
  - `grep` in `gdbstub/meson.build`, `tcg/meson.build`, subprojects, `hw/remote/meson.build`
  - `head -5 scripts/meson-buildoptions.sh`; `grep update-buildoptions Makefile`; `sed -n 386,393p meson_options.txt`; `grep vfio_user_server|modules meson_options.txt`
  - `ls python python/qemu`; `grep -n "^\[" pythondeps.toml`; `sed -n 1,30p pyvenv/meson.build`; `grep mkvenv configure`
  - `sed -n 215,235p tests/unit/meson.build`; `grep -n` in `tests/unit/test-multi-target.c`; `git log -1 -S multi_target_supported_targets -- meson.build` → `8b395deb94`
