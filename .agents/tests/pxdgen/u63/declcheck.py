#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# Local harness code (qemu:U63); not QEMU source and not pxdgen code.
#
# Declaration-set check for a genext.py tree.  Each umbrella is parsed
# once with libclang in its real context (the same anchor flags as
# genext.py).  Every named function, typedef, record, enum and extern
# variable that the umbrella declares in a file under the library roots
# is expected in that file's pxd; every function the pxd declares is
# expected among the umbrella's declarations.  A difference shows a
# declaration that the per-header forced-include parse gained or lost,
# for example one under an #if whose controlling #define sits in an
# ancestor's text.
#
# Usage: declcheck.py --scriptroot ROOT --src SRC --build B --libclang DIR
#          [--class NAME=ANCHOR,...] --umbrella U [...] [--define D]
#          [--exclude REL] --tree OUT
# Needs the clang bindings that match --libclang on sys.path.
import argparse
import importlib.util
import os
import re
import sys

import clang.cindex as ci

ap = argparse.ArgumentParser()
for a in ('scriptroot', 'src', 'build', 'libclang', 'tree'):
    ap.add_argument('--' + a, required=True)
ap.add_argument('--class', dest='cls',
                default='common=qom/object.c,@libqom.a.p/,!CONFIG_SOFTMMU,'
                '!COMPILING_SYSTEM_VS_USER,!CPU_DEFS_H,!COMPILING_PER_TARGET')
ap.add_argument('--umbrella', action='append', required=True)
ap.add_argument('--define', action='append', default=[])
ap.add_argument('--exclude', action='append', default=[])
# qemu:U97: with --header, only these headers are expected in the tree
# (the library-mode output filter); without it the check is unchanged.
ap.add_argument('--header', action='append', default=[])
args = ap.parse_args()

# Do not leave a __pycache__ in the QEMU scripts directory
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location(
    'pg', os.path.join(args.scriptroot, 'scripts/pxdgen-gen.py'))
pg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pg)

ci.Config.set_library_path(args.libclang)
name, cls = pg.parse_class(args.cls)
includes, defines, clang_args = pg.CompDB(
    os.path.join(args.build, 'compile_commands.json')).flags(name, cls,
                                                             args.src)
ext = [p for o in pg.INCLUDE_ORDER for p in includes[o]
       if not (p.startswith(args.src) or p.startswith(args.build))]
cargs = ['-x', 'c']
for o in pg.INCLUDE_ORDER:
    for p in includes[o]:
        cargs += [o, p]
cargs += ['-I', pg.resource_dir(args.libclang)]
cargs += ['-D' + d for d in defines] + clang_args

KINDS = {ci.CursorKind.FUNCTION_DECL: 'function',
         ci.CursorKind.TYPEDEF_DECL: 'typedef',
         ci.CursorKind.STRUCT_DECL: 'record',
         ci.CursorKind.UNION_DECL: 'record',
         ci.CursorKind.ENUM_DECL: 'enum',
         ci.CursorKind.VAR_DECL: 'variable'}

expected = {}          # pxd relpath -> {name: kind}
for u in args.umbrella:
    path = next((os.path.join(r, u) for r in ext
                 if os.path.isfile(os.path.join(r, u))), None)
    if path is None:
        sys.exit(f'declcheck: {u} not found in {ext}')
    tu = ci.Index.create().parse(path, cargs)
    errs = [d for d in tu.diagnostics if d.severity >= 3]
    if errs:
        sys.exit(f'declcheck: {u}: {len(errs)} clang errors, first: '
                 f'{errs[0].spelling}')
    for c in tu.cursor.get_children():
        kind = KINDS.get(c.kind)
        if not kind or not c.spelling or c.location.file is None:
            continue
        f = os.path.normpath(c.location.file.name)
        root = next((r for r in sorted(ext, key=len, reverse=True)
                     if f.startswith(r + '/')), None)
        if root is None:
            continue
        rel = os.path.relpath(f, root)
        if rel in args.exclude or (args.header and rel not in args.header):
            continue
        if kind in ('record', 'enum') and 'unnamed' in c.spelling:
            continue
        pxd = os.path.splitext(rel)[0].replace('-', '_') + '.pxd'
        expected.setdefault(pxd, {})[c.spelling] = kind

FUNC = re.compile(r'^\s+(?!ctypedef|cdef|#)[^()]*?\b(\w+)\((?!\*)')
missing = extra = files = 0
for pxd in sorted(set(expected) | {
        os.path.relpath(os.path.join(d, f), args.tree)
        for d, _, fs in os.walk(args.tree) for f in fs}):
    names = expected.get(pxd, {})
    p = os.path.join(args.tree, pxd)
    text = open(p).read() if os.path.exists(p) else ''
    words = set(re.findall(r'\w+', text))
    lost = sorted(n for n in names if n not in words)
    funcs = {m.group(1) for line in text.splitlines()
             for m in [FUNC.match(line)] if m}
    gained = sorted(n for n in funcs
                    if names.get(n) != 'function')
    files += 1
    missing += len(lost)
    extra += len(gained)
    if lost or gained:
        print(f'{pxd}: missing {lost[:8]}{"..." if len(lost) > 8 else ""} '
              f'extra functions {gained[:8]}')
total = sum(len(v) for v in expected.values())
print(f'declcheck: {files} pxd files, {total} expected declarations, '
      f'{missing} missing, {extra} unexpected functions')
sys.exit(1 if missing or extra else 0)
