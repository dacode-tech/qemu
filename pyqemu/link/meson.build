# SPDX-License-Identifier: GPL-2.0-or-later

# The schema module of the pyqemu link protocol (D6 R2, D33): protoc
# compiles link.proto into <build>/pyqemu/link/link_pb2.py, a build
# output that is never hand-edited or checked in.  pyqemu.link loads it
# with load_schema('<build>') or PYQEMU_LINK_GENDIR=<build>.  The C build
# does not use it; it is built on demand ("meson compile
# pyqemu-link-schema") and for the pyqemu link test.  protoc 3.20 or
# later: older protoc emits modules without the builder API.
pyqemu_protoc = find_program('protoc', version: '>=3.20', required: false)
pyqemu_link_schema = disabler()
if pyqemu_protoc.found()
  # protoc names the output after the .proto path below -I: with the
  # source root as -I and the build root as --python_out it writes
  # exactly this directory's link_pb2.py.  protoc matches -I as a text
  # prefix, so the .proto is named by its absolute path, not @INPUT@.
  pyqemu_link_schema = custom_target('pyqemu-link-schema-py',
    input: files('link.proto'),
    output: 'link_pb2.py',
    command: [pyqemu_protoc, '-I', meson.project_source_root(),
              '--python_out=' + meson.project_build_root(),
              meson.current_source_dir() / 'link.proto'],
    build_by_default: false)
  alias_target('pyqemu-link-schema', pyqemu_link_schema)
endif
