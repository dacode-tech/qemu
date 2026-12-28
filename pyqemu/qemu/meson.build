# SPDX-License-Identifier: GPL-2.0-or-later

# The qemu namespace package of the Python bindings: one extension per
# system target, qemu._qemu_<target>, built from _qemu.pyx.  There is no
# __init__.py, so this directory and the source tree's python/qemu are
# portions of the same namespace package and neither shadows the other;
# do not add one.  The directory is not under python/, which configure
# symlinks into the build tree.
#
# The extension is not built by default.  Configure with
# CYTHON=<venv>/bin/cython (or a machine file "cython" entry),
# --enable-python-bindings and --enable-pxdgen, then:
#
#   ninja -C <build> pyqemu-<target>          # e.g. pyqemu-arm-softmmu
#   PYTHONPATH=<build>/pyqemu python3 -c 'import qemu._qemu_arm'
#   meson test -C <build> --suite pyqemu

pyqemu_glib = 'glib-2.0'
pyqemu_extensions = {}

pyqemu_ext_targets = {}
foreach target, info : pyqemu_targets
  if target in pxdgen_target_trees
    pyqemu_ext_targets += {target: info}
  endif
endforeach

# The shared core (D23): libpyqemu-core.so holds one copy of the
# target-independent QEMU code that every extension links.  The objects
# of common_all and libsystem are selected per target by its Kconfig, so
# the core takes the ones every built target uses and each extension
# keeps the rest of its own selection; the process then registers the
# same QOM types as the target's qemu-system binary.
pyqemu_shared = {'common': [], 'system': []}
pyqemu_rest = {}
foreach kind : ['common', 'system']
  first = true
  foreach target, info : pyqemu_ext_targets
    if first
      pyqemu_shared += {kind: info[kind + '_sources']}
      first = false
    else
      shared = []
      foreach src : info[kind + '_sources']
        if src in pyqemu_shared[kind]
          shared += src
        endif
      endforeach
      pyqemu_shared += {kind: shared}
    endif
  endforeach
endforeach
# pyqemu-regblock.c (U257, below) is core code on the Register API, but
# hw/core/register.c is in a target's selection only when its devices
# select CONFIG_REGISTER (hw/core/meson.build).  The core always takes
# it, once: added to the shared set here (libsystem compiles every
# system_ss source), it is left out of every target's rest below.  A
# target without CONFIG_REGISTER then also registers the QOM type
# qemu-register-array, which its qemu-system binary does not.
pyqemu_register_src = []
foreach src : system_ss.all_sources()
  if src.full_path() == meson.project_source_root() / 'hw/core/register.c'
    pyqemu_register_src += src
  endif
endforeach
if pyqemu_register_src.length() != 1
  error('pyqemu: hw/core/register.c not found once in system_ss')
endif
if pyqemu_register_src[0] not in pyqemu_shared['system']
  pyqemu_shared += {'system': pyqemu_shared['system'] + pyqemu_register_src}
endif
foreach target, info : pyqemu_ext_targets
  rest = {'common': [], 'system': []}
  foreach kind : ['common', 'system']
    foreach src : info[kind + '_sources']
      if src not in pyqemu_shared[kind]
        rest += {kind: rest[kind] + [src]}
      endif
    endforeach
  endforeach
  pyqemu_rest += {target: rest}
endforeach

# libqemuutil without stub_ss: the stubs define fallbacks for code that
# a system emulator links for real (stubs/cpus-queue.c, iothread-lock.c,
# ...).  Static links take them only for symbols nothing else defines;
# in a shared core they would be a second definition of live state.
# They go into this archive instead, linked without --whole-archive by
# each extension, after the core.
pyqemu_stubs = static_library('pyqemu-stubs',
  objects: libqemuutil.extract_objects(stub_ss.sources()),
  pic: true,
  build_by_default: false)

# The core's objects, collected in one archive so that the symbol policy
# script and the core link see the same set.
# The libraries are taken as objects, not with link_whole, because
# libio links libqemuutil, stubs included, and link_whole would carry
# libqemuutil.a into the core's link line.
pyqemu_core_objects = [libqemuutil.extract_objects(util_ss.sources()),
                       common_all.extract_objects(pyqemu_shared['common']),
                       libsystem.extract_objects(pyqemu_shared['system'])]
foreach lib : [libqom, libevent_loop_base, libauthz, libcrypto, libio,
               libmigration, libblock, libblockdev, libqmp, libchardev,
               libhwcore, libaudio, libui]
  pyqemu_core_objects += lib.extract_all_objects(recursive: false)
endforeach
# pyqemu-board.c is the fork's generic machine type and its construction
# hook (D20, M1).  It is core code (Q6): every extension registers the
# pyqemu-board machine class, and the symbol policy exports the
# pyqemu_board_* functions that the Cython glue calls.  pyqemu-peripheral.c
# is the generic Python peripheral device type and its MemoryRegion bridge
# (U27), core code for the same reason.  pyqemu-vclock.c is the
# per-machine virtual-clock hook for lockstep grant boundaries (U216,
# virtual-clock-hook.md), core code beside them.  pyqemu-regblock.c is
# the generic SVD-backed register block of the svd_stub implementation
# (U257), on the Register API, whose hw/core/register.c the shared set
# above always contains.  pyqemu-attrs-gate.c is the generic
# transaction-attribute gate (D72, D65): the initiator-side filter in
# front of a link window and the per-access gate of a firewall model.
# pyqemu-attrs-iommu.c is its IOMMU form, the per-world port of a firewall
# in front of a RAM (U395).
pyqemu_core_objs = static_library('pyqemu-core-objs',
  files('pyqemu-attrs-gate.c', 'pyqemu-attrs-iommu.c', 'pyqemu-board.c',
        'pyqemu-peripheral.c', 'pyqemu-regblock.c', 'pyqemu-vclock.c') + genh,
  # system-mode code, compiled as libsystem's sources are: pyqemu-board.c
  # reaches tb_invalidate_phys_range() through exec/translation-block.h
  # for the D70 code flush of shared RAM
  c_args: ['-DCONFIG_SOFTMMU', '-DCOMPILING_SYSTEM_VS_USER'],
  objects: pyqemu_core_objects,
  pic: true,
  build_by_default: false)

pyqemu_core_deps = []
foreach dep : util_ss.dependencies() + [libm, threads, glib, socket, malloc,
                                         rt, pixman, opengl]
  pyqemu_core_deps += dep
endforeach
foreach target, info : pyqemu_ext_targets
  foreach dep : info['deps']
    pyqemu_core_deps += dep.partial_dependency(compile_args: true,
                                               includes: true,
                                               link_args: true)
  endforeach
endforeach

# The export policy (D23).  The QEMU objects are compiled with default
# visibility, and they are shared with the qemu-system-* binaries, so
# the policy is applied at link time: a generated version script makes
# every symbol local except the ones the extensions reference
# (pyqemu-symbols.py), and -Bsymbolic binds the core's own references
# inside the core, so nothing loaded earlier in the process (libpython,
# another library) can interpose a QEMU function.  libfdt, libvduse and
# libvhost-user are linked whole and are part of the defined set, so an
# extension that references them finds them exported by the core.  The
# top-level meson.build builds this directory only on ELF hosts with a
# GNU-compatible linker and nm (pyqemu_nm).
pyqemu_symbols = find_program('pyqemu-symbols.py')
pyqemu_core_users = [pyqemu_stubs]
foreach target, info : pyqemu_ext_targets
  pyqemu_core_users += info['stubs']
endforeach

# The Cython glue of each extension, compiled before any link so that
# the core's symbol policy sees what the bindings call.
pyqemu_glue = {}
pyqemu_target_objs = {}
foreach target, info : pyqemu_ext_targets
  module = '_qemu_' + info['name']
  link_deps = []
  foreach dep : info['deps']
    link_deps += dep.partial_dependency(compile_args: true, includes: true)
  endforeach
  # The pxd include roots (D30): the common tree, the tree of the
  # target's base arch when it has one (target/<arch>/ headers), and
  # glib.  No tree is copied per target.
  pxd_roots = ['-I', meson.project_build_root() / 'pxd' / 'common']
  if info['base_arch'] in pxdgen_target_arch_trees
    pxd_roots += ['-I', meson.project_build_root() / 'pxd' /
                  ('target-' + info['base_arch'])]
  endif
  pxd_roots += ['-I', meson.project_build_root() / 'pyqemu' / pyqemu_glib]
  # The target's boot-firmware emulation for the direct boot (D69 1A):
  # Arm's calls arm_emulate_firmware_reset() and is compiled as the
  # target/arm common objects are (target/arm/cpu.c: the target's
  # include directory, CPU_DEFS_H, the system flags); the other targets
  # take pyqemu-target-nofw.c in the glue, which reports none.
  fw_src = []
  fw_whole = []
  if info['base_arch'] == 'arm'
    fw_whole += static_library('pyqemu-' + target + '-fw',
      files('pyqemu-arm-boot.c'), genh,
      include_directories: include_directories('../../target/arm'),
      c_args: ['-DCPU_DEFS_H', '-DTARGET_ARCH_PREFIX=target_arm',
               '-DCOMPILING_SYSTEM_VS_USER', '-DCONFIG_SOFTMMU'],
      dependencies: link_deps,
      pic: true,
      build_by_default: false)
  else
    fw_src += files('pyqemu-target-nofw.c')
  endif
  glue = static_library('pyqemu-' + target + '-glue',
    files('_qemu.pyx', 'target-select.c') + fw_src,
    # the generated trees are cimported, so they are built first
    pxdgen_target_trees[target], pxdgen_library_trees[pyqemu_glib], genh,
    link_whole: fw_whole,
    cython_args: ['--module-name', 'qemu.' + module] + pxd_roots,
    # qemu/osdep.h comes first in every C file, including Cython's output
    c_args: ['-include', 'qemu/osdep.h',
             '-DPYQEMU_TARGET_NAME="' + info['name'] + '"'],
    dependencies: link_deps + [python.dependency()],
    pic: true,
    build_by_default: false)

  # The per-target state: the target's own qemu-<target> objects
  # (target-info-def.c, translators), common_<arch>/system_<arch> and the
  # common_all/libsystem objects that are not in the core.
  objs = static_library('pyqemu-' + target + '-objs',
    objects: [info['lib'].extract_all_objects(recursive: false),
              common_all.extract_objects(pyqemu_rest[target]['common']),
              libsystem.extract_objects(pyqemu_rest[target]['system'])] +
             info['arch_objects'],
    pic: true,
    build_by_default: false)
  pyqemu_glue += {target: glue}
  pyqemu_target_objs += {target: objs}
  pyqemu_core_users += [glue, objs]
endforeach

pyqemu_core_whole = libfdt_libs + libvduse_libs + vhost_user_libs
pyqemu_core_map = custom_target('pyqemu-core.map',
  output: 'pyqemu-core.map',
  command: [pyqemu_symbols, '--nm', pyqemu_nm, '--output', '@OUTPUT@',
            '--defined', pyqemu_core_objs] + pyqemu_core_whole +
           ['--users'] + pyqemu_core_users,
  build_by_default: false)

pyqemu_core = shared_library('pyqemu-core',
  files('main-shim.c'),
  link_whole: [pyqemu_core_objs] + pyqemu_core_whole,
  dependencies: pyqemu_core_deps,
  # The core leaves two kinds of symbols to the extension: the per-arch
  # functions that common code calls (arm_set_cpu_on, gicv3_cpuif_update,
  # qmp_query_gic_capabilities, ...) and the ones that only a stub
  # defines when the target lacks the real code (kvm_allowed, ...).  It
  # is linked with undefined symbols, and the extension's link binds
  # them, one target per process (tests/pyqemu/check_symbols.py).
  override_options: ['b_lundef=false'],
  link_args: ['-Wl,--version-script=' + pyqemu_core_map.full_path(),
              '-Wl,-Bsymbolic'],
  link_depends: pyqemu_core_map,
  build_by_default: false,
  install: false)
alias_target('pyqemu-core', pyqemu_core)

foreach target, info : pyqemu_ext_targets
  module = '_qemu_' + info['name']

  # The QEMU objects are linked from the archives below; keep only the
  # compile flags and the external libraries of the target's dependencies.
  link_deps = []
  foreach dep : info['deps']
    link_deps += dep.partial_dependency(compile_args: true, includes: true,
                                        link_args: true)
  endforeach

  stubs = info['stubs'] + [pyqemu_stubs]
  # The extension exports PyInit_<module> and what the core calls back;
  # the .syms file makes the link resolve the core's undefined symbols
  # from the stubs when the target does not define them.
  ext_map = custom_target('pyqemu-' + target + '.map',
    output: ['pyqemu-' + target + '.map', 'pyqemu-' + target + '.syms'],
    command: [pyqemu_symbols, '--nm', pyqemu_nm, '--output', '@OUTPUT0@',
              '--name', 'PyInit_' + module,
              '--defined', pyqemu_glue[target], pyqemu_target_objs[target]] +
             stubs + ['--users', pyqemu_core_objs,
                      '--force-output', '@OUTPUT1@', '--force-from'] + stubs,
    build_by_default: false)

  ext = python.extension_module(module,
    link_whole: [pyqemu_glue[target], pyqemu_target_objs[target]],
    # the stubs last, after the core: only for what nothing defines
    link_with: [pyqemu_core] + stubs,
    dependencies: link_deps + [python.dependency()],
    # -Bsymbolic as in the core: the extension's references to its own
    # exports (the back-references of the core) bind inside it.
    link_args: ['-Wl,--version-script=' + ext_map[0].full_path(),
                '-Wl,-Bsymbolic', '@' + ext_map[1].full_path()],
    link_depends: [ext_map[0], ext_map[1]],
    build_by_default: false,
    install: false)
  pyqemu_extensions += {target: {
    'module': 'qemu.' + module,
    'name': info['name'],
    'ext': ext,
    # for the symbol check (tests/pyqemu/check_symbols.py)
    'objs': [pyqemu_glue[target], pyqemu_target_objs[target]],
    'stubs': stubs,
  }}
  alias_target('pyqemu-' + target, ext)
endforeach
