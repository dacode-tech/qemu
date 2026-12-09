# SPDX-License-Identifier: GPL-2.0-or-later

# Smoke test of the Python extension qemu._qemu_<target>: it imports the
# module from the build tree, next to the source tree's python/qemu, in
# a child process and runs its smoke().  Run: meson test --suite pyqemu
# pyqemu_extensions is empty unless have_pyqemu.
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

# Subprocess isolation and QMP control (U34): stock qemu-system-arm
# machines driven by the pure-Python pyqemu coordinator, which never
# imports the extension, so it does not need have_pyqemu.  The script
# skips (77) without qemu.qmp or on a non-POSIX host.
if 'qemu-system-arm' in emulators
  test('pyqemu-subprocess-arm', python,
       args: [files('test_subprocess.py'),
              '--binary', emulators['qemu-system-arm'].full_path()],
       depends: emulators['qemu-system-arm'],
       suite: 'pyqemu',
       timeout: 180)
endif
