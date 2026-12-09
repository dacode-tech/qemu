# SPDX-License-Identifier: GPL-2.0-or-later

# Smoke test of the Python extension qemu._qemu_<target>: it imports the
# module from the build tree, next to the source tree's python/qemu, in
# a child process and runs its smoke().  Run: meson test --suite pyqemu
foreach target, info : pyqemu_extensions
  test('pyqemu-smoke-' + target, python,
       args: [files('smoke.py'),
              '--pkgdir', meson.project_build_root() / 'pyqemu',
              '--srcdir', meson.project_source_root() / 'python',
              '--module', info['module'],
              '--expect', info['ext'].full_path()],
       depends: info['ext'],
       suite: 'pyqemu')
endforeach
