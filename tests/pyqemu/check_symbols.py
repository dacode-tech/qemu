#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# Symbol check of the pyqemu shared core and one extension (D23).
#
# The core libpyqemu-core.so holds the target-independent QEMU objects;
# the extension qemu._qemu_<target> holds the target's own objects and
# links the core and, after it, the stub archives.  The check reads the
# built objects with nm, readelf and ldd and fails unless:
#
# - the extension has the core as DT_NEEDED and the core's SONAME is
#   libpyqemu-core.so;
# - the core exports only symbols that its own objects define globally:
#   no stub, no per-target symbol;
# - no stub object is a member of the core's objects, and the core has
#   no stub copy of a symbol it does not define for real;
# - no symbol is defined in both: the extension contains no global of
#   the core's objects and the core no global of the extension's;
# - the extension exports only PyInit_<module> and the symbols the core
#   references, and every symbol the core leaves unresolved on its own
#   is one of them.
#
# Usage: check_symbols.py --nm NM --readelf READELF --module NAME
#          --core CORE.so --core-objs A.a... --ext EXT.so
#          --ext-objs B.a... --stubs C.a...

import argparse
import os
import re
import subprocess
import sys

def run(*cmd):
    return subprocess.run(cmd, check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True).stdout


def nm(tool, *args):
    """(name, type) pairs from nm -P, archive member headers skipped."""
    for line in run(tool, '-P', *args).splitlines():
        tokens = line.split()
        if len(tokens) >= 2:
            yield tokens[0], tokens[1]


def global_defs(tool, archives):
    # nm's own filter, not the type letter: 'w'/'v' are weak undefined
    # and 'W'/'V' weak defined in binutils and llvm-nm alike.
    return {n for n, t in nm(tool, '-g', '--defined-only', *archives)}


def members(tool, archives):
    """The object members of the archives, as paths normalized against
    the build directory (QEMU archives are thin, with member paths
    relative to the archive)."""
    result = set()
    for archive in archives:
        base = os.path.dirname(archive)
        for line in run(tool, '-P', '-A', archive).splitlines():
            head = line.split()[0] if line.split() else ''
            if head.startswith(archive + '[') and head.endswith(']:'):
                member = head[len(archive) + 1:-2]
                result.add(os.path.normpath(os.path.join(base, member)))
    return result


def symtab(tool, obj):
    """Every defined name of the static symbol table, local or not,
    without compiler-generated names (foo.0, CSWTCH.1, _GLOBAL_...)."""
    return {n for n, t in nm(tool, '--defined-only', obj)
            if '.' not in n and not re.match(r'_[A-Z_]', n)}


def dynamic(tool, obj, undefined):
    flag = '--undefined-only' if undefined else '--defined-only'
    return {n.split('@')[0] for n, t in nm(tool, '-D', flag, obj)}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--nm', required=True)
    parser.add_argument('--readelf', required=True)
    parser.add_argument('--module', required=True)
    parser.add_argument('--core', required=True)
    parser.add_argument('--core-objs', nargs='+', required=True)
    parser.add_argument('--ext', required=True)
    parser.add_argument('--ext-objs', nargs='+', required=True)
    parser.add_argument('--stubs', nargs='+', required=True)
    args = parser.parse_args()

    failed = []

    def check(ok, msg, names=()):
        names = sorted(names)
        status = 'ok' if ok else 'FAIL'
        print(f'{status}: {msg}' + (f' ({len(names)})' if names else ''))
        for name in names[:40]:
            print(f'    {name}')
        if not ok:
            failed.append(msg)

    core_dyn = run(args.readelf, '-d', args.core)
    ext_dyn = run(args.readelf, '-d', args.ext)
    check('Library soname: [libpyqemu-core.so]' in core_dyn,
          'core SONAME is libpyqemu-core.so')
    check('Shared library: [libpyqemu-core.so]' in ext_dyn,
          'extension has libpyqemu-core.so as DT_NEEDED')

    core_defs = global_defs(args.nm, args.core_objs)
    ext_defs = global_defs(args.nm, args.ext_objs)
    stub_defs = global_defs(args.nm, args.stubs)
    core_syms = symtab(args.nm, args.core)
    ext_syms = symtab(args.nm, args.ext)
    core_exports = dynamic(args.nm, args.core, False)
    ext_exports = dynamic(args.nm, args.ext, False)
    print(f'info: core objects define {len(core_defs)} globals, '
          f'the core exports {len(core_exports)}')
    print(f'info: extension objects define {len(ext_defs)} globals, '
          f'the extension exports {len(ext_exports)}')

    check(not core_exports - core_defs,
          'the core exports only globals of its own objects',
          core_exports - core_defs)
    check(not core_exports & (stub_defs - core_defs),
          'the core exports no stub', core_exports & (stub_defs - core_defs))
    check(not core_exports & ext_defs,
          'the core exports no per-target symbol', core_exports & ext_defs)

    check(not ext_syms & core_defs,
          'the extension defines no global of the core',
          ext_syms & core_defs)
    check(not core_syms & ext_defs,
          'the core defines no global of the extension',
          core_syms & ext_defs)
    # By member, not by symbol: the core defines bql_locked and
    # cpus_queue for real and the stubs define fallbacks of the same
    # names, so a stub object moved into the core's objects would not
    # show up as a new symbol.
    stub_members = members(args.nm, args.stubs)
    core_members = members(args.nm, args.core_objs)
    print(f'info: {len(core_members)} core members, '
          f'{len(stub_members)} stub members')
    check(bool(stub_members) and bool(core_members),
          'the archive members are listed')
    check(not core_members & stub_members,
          'no stub object is a member of the core objects',
          core_members & stub_members)
    check(not core_syms & (stub_defs - core_defs),
          'the core contains no stub-only symbol',
          core_syms & (stub_defs - core_defs))

    # ldd -r relocates the core without the extension and lists what
    # stays unresolved: the symbols the extension must provide.
    unresolved = set(re.findall(r'undefined symbol: (\S+)',
                                run('ldd', '-r', args.core)))
    core_undef = dynamic(args.nm, args.core, True)
    backrefs = ext_exports & core_undef
    print(f'info: the core leaves {len(unresolved)} symbols to the '
          f'extension')
    check(not unresolved - ext_exports,
          'the extension exports every symbol the core leaves unresolved',
          unresolved - ext_exports)
    pyinit = 'PyInit_' + args.module.split('.')[-1]
    check(ext_exports == backrefs | {pyinit},
          f'the extension exports only {pyinit} and what the core uses',
          ext_exports - backrefs - {pyinit})
    print('info: core references resolved by the extension:')
    for name in sorted(backrefs):
        print(f'    {name}' + (' (stub)' if name not in ext_defs else ''))

    print('FAIL' if failed else 'PASS')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
