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
foreach target, info : pyqemu_targets
  if target not in pxdgen_target_trees
    continue
  endif
  module = '_qemu_' + info['name']

  # The QEMU objects are linked from the archives below; keep only the
  # compile flags and the external libraries of the target's dependencies.
  link_deps = []
  foreach dep : info['deps']
    link_deps += dep.partial_dependency(compile_args: true, includes: true,
                                        link_args: true, links: true)
  endforeach

  ext = python.extension_module(module,
    files('_qemu.pyx', 'main-shim.c'),
    # the generated trees are cimported, so they are built first
    pxdgen_target_trees[target], pxdgen_library_trees[pyqemu_glib], genh,
    cython_args: ['--module-name', 'qemu.' + module,
                  '-I', meson.project_build_root() / 'pxd' / target,
                  '-I', meson.project_build_root() / 'pyqemu' / pyqemu_glib],
    # qemu/osdep.h comes first in every C file, including Cython's output
    c_args: ['-include', 'qemu/osdep.h'],
    link_whole: [libqom, libauthz, libblock, libblockdev, libcrypto, libio,
                 libmigration, info['lib'], libhwcore, libchardev,
                 libevent_loop_base, libqmp, libui, libaudio],
    link_with: [common_all, libqemuutil] + libfdt_libs + libvduse_libs +
               vhost_user_libs,
    dependencies: link_deps + [python.dependency()],
    build_by_default: false,
    install: false)
  pyqemu_extensions += {target: {'module': 'qemu.' + module, 'ext': ext}}
  alias_target('pyqemu-' + target, ext)
endforeach
