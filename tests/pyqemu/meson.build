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
              '--target', info['name'],
              '--expect', info['ext'].full_path()],
       depends: info['ext'],
       suite: 'pyqemu')
endforeach

# The shared core (D23): the symbol check of the core and each
# extension (exports, duplicates, stubs, the symbols the core leaves to
# the extension), and one target per process.  ldd -r is the glibc
# loader's, so the symbol check is Linux-only.
pyqemu_readelf = find_program('readelf', required: false)
if host_os == 'linux' and pyqemu_readelf.found()
  foreach target, info : pyqemu_extensions
    test('pyqemu-symbols-' + target, python,
         args: [files('check_symbols.py'),
                '--nm', pyqemu_nm, '--readelf', pyqemu_readelf,
                '--module', info['module'],
                '--core', pyqemu_core,
                '--core-objs', pyqemu_core_objs] + pyqemu_core_whole +
               ['--ext', info['ext'],
                '--ext-objs'] + info['objs'] +
               ['--stubs'] + info['stubs'],
         depends: [pyqemu_core, pyqemu_core_objs, info['ext']] +
                  info['objs'] + info['stubs'] + pyqemu_core_whole,
         suite: 'pyqemu')
  endforeach
endif
# QOM module init of one extension in a fresh process: no type is
# registered twice and the machine classes are the ones that
# qemu-system-<target> -machine help lists, without its alias lines.
# The counts follow the configured boards; update them with the
# Kconfig defaults.  A target without a count has no test.
pyqemu_machine_classes = {
  'arm-softmmu': 96,
  'aarch64-softmmu': 110,
}
foreach target, info : pyqemu_extensions
  if target in pyqemu_machine_classes
    test('pyqemu-qom-init-' + target, python,
         args: [files('qom_init.py'),
                '--pkgdir', meson.project_build_root() / 'pyqemu',
                '--module', info['module'],
                '--target', info['name'],
                '--machines', pyqemu_machine_classes[target].to_string()],
         depends: info['ext'],
         suite: 'pyqemu')
  endif
endforeach
if pyqemu_extensions.keys().length() > 1
  foreach first, info : pyqemu_extensions
    foreach second, other : pyqemu_extensions
      if first != second
        test('pyqemu-one-target-' + first + '-' + second, python,
             args: [files('one_target.py'),
                    '--pkgdir', meson.project_build_root() / 'pyqemu',
                    '--first', info['module'],
                    '--first-target', info['name'],
                    '--second', other['module']],
             depends: [info['ext'], other['ext']],
             suite: 'pyqemu')
      endif
    endforeach
  endforeach
endif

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
