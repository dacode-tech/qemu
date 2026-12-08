#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# Local harness code (qemu:U63); not QEMU source and not pxdgen code.
#
# Generate an external-library pxd tree ("umbrella-prefix batch", pxdgen
# file mode).  Prototype of the library mode proposed for
# scripts/pxdgen-gen.py; it imports that script for CompDB, collect()
# and install() and does not modify it.  pxdgen runs as a separate
# program.
#
# For each umbrella U, clang -H lists every file U reaches, in first-
# inclusion order.  Each file H under the library roots is parsed as
# the main file with the earlier siblings of H and of each of its
# ancestors force-included (see the comment at the -H walk).  Roots are
# the include directories of the anchor's compile_commands.json entry
# outside the source and build roots that the umbrellas reach.  Any
# clang error fails the run; a header with no declarations is allowed.
#
# Usage: genext.py --scriptroot QEMU-SCRIPTS-ROOT --src SRC --build B
#          --libclang DIR --pxdgen PXDGEN [--class NAME=ANCHOR,...]
#          --umbrella glib.h [--umbrella ...] --define __GLIB_H_INSIDE__
#          [--exclude REL] --output-dir OUT --stamp STAMP [-j N]
import argparse
import concurrent.futures
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile

ap = argparse.ArgumentParser()
for a in ('scriptroot', 'src', 'build', 'libclang', 'pxdgen',
          'output-dir', 'stamp'):
    ap.add_argument('--' + a, required=True)
ap.add_argument('--define', action='append', default=[])
ap.add_argument('--umbrella', action='append', required=True)
ap.add_argument('--class', dest='cls',
                default='common=qom/object.c,@libqom.a.p/,!CONFIG_SOFTMMU,'
                '!COMPILING_SYSTEM_VS_USER,!CPU_DEFS_H,!COMPILING_PER_TARGET',
                help='anchor class, scripts/pxdgen-gen.py --class syntax')
ap.add_argument('--exclude', action='append', default=[],
                help='header (relative to its root) not to generate')
ap.add_argument('-j', type=int, default=8)
args = ap.parse_args()

# Do not leave a __pycache__ in the QEMU scripts directory
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location(
    'pg', os.path.join(args.scriptroot, 'scripts/pxdgen-gen.py'))
pg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pg)

clsname, cls = pg.parse_class(args.cls)
compdb = pg.CompDB(os.path.join(args.build, 'compile_commands.json'))
includes, defines, clang_args = compdb.flags(clsname, cls, args.src)
resdir = pg.resource_dir(args.libclang)
ext = [p for o in pg.INCLUDE_ORDER for p in includes[o]
       if not (p.startswith(args.src) or p.startswith(args.build))]

clang = os.path.join(os.path.dirname(args.libclang), 'bin', 'clang')
base = []
for o in pg.INCLUDE_ORDER:
    for p in includes[o]:
        base += [o, p]
base += ['-D' + d for d in defines] + clang_args

# Every umbrella and every file it reaches under the library roots, in
# first-inclusion order (clang -H).  A file H is parsed as the main file
# with the earlier siblings of H and of each of its ancestors (in the
# same umbrella) force-included, in the same order: the context the
# umbrella gives H, minus the text of its ancestors before the #include.
# An ancestor is never forced, so a #pragma once main file is not
# re-entered, and a forced file brings its own subtree, so an unguarded
# header is not included twice.  A file reached by several umbrellas is
# generated once, in the context of the first.  Text of an ancestor
# before the #include can be lost silently; declcheck.py verifies the
# resulting declaration set.
order, ancestors, forced_by = [], {}, {}
for name in args.umbrella:
    umbrella = next((os.path.join(r, name) for r in ext
                     if os.path.isfile(os.path.join(r, name))), None)
    if umbrella is None:
        pg.error(f'{name} not found in the external include dirs {ext}')
    h = subprocess.run([clang, '-x', 'c', '-fsyntax-only', '-H'] + base +
                       [umbrella], capture_output=True, text=True)
    if h.returncode:
        pg.error('clang -H failed:\n' + h.stderr)
    seen, stack, within = [umbrella], [], {}
    if umbrella not in ancestors:
        ancestors[umbrella] = set()
        forced_by[umbrella] = []
        order.append(umbrella)
    for line in h.stderr.splitlines():
        m = re.match(r'^(\.+) (.*)$', line)
        if not m:
            continue
        depth, path = len(m.group(1)), os.path.normpath(m.group(2))
        del stack[depth - 1:]
        if path not in seen:
            if path not in ancestors:
                # Preceding siblings of H and of each of its ancestors:
                # a forced file brings its own subtree.
                ancestors[path] = set(stack)
                forced_by[path] = [p for p in seen[1:] if p not in stack
                                   and within[p] <= set(stack)]
                order.append(path)
            within[path] = set(stack)
            seen.append(path)
        stack.append(path)
roots = [r for r in ext if any(p.startswith(r + '/') for p in order)]


def rel(path):
    for r in sorted(roots, key=len, reverse=True):
        if path.startswith(r + '/'):
            return os.path.relpath(path, r)
    raise ValueError(path)


inside = [p for p in order if any(p.startswith(r + '/') for r in roots)]
inside = [p for p in inside if rel(p) not in args.exclude]
print(f'umbrellas {args.umbrella}; roots {roots}; {len(inside)} headers',
      file=sys.stderr)


def run(k, stage):
    header = inside[k]
    out = os.path.join(stage, str(k))
    os.makedirs(out)
    cmd = [args.pxdgen, '-L', args.libclang, '-x', 'c', '-j', '1',
           '-p', roots[0]]
    for r in roots:
        cmd += ['-P', r]
    for o in pg.INCLUDE_ORDER:
        for p in includes[o]:
            cmd += ['-I', p]
    cmd += ['-I', resdir]
    for d in defines + args.define:
        cmd += ['-D', d]
    forced = [p for p in forced_by[header]
              if any(p.startswith(r + '/') for r in roots)]
    for prev in forced:
        cmd += ['-i', rel(prev)]
    for a in clang_args:
        cmd.append('--clang-arg=' + a)
    cmd += ['-o', out, header]
    env = dict(os.environ, PYTHONHASHSEED='0', PYTHONDONTWRITEBYTECODE='1')
    p = subprocess.run(cmd, cwd=out, env=env, capture_output=True, text=True)
    diags = [l for l in pg.ANSI.sub('', p.stderr).splitlines()
             if pg.DIAG.match(l)]
    return k, header, p.returncode, diags, out, cmd, len(forced)


parent = os.path.dirname(os.path.abspath(args.output_dir))
os.makedirs(parent, exist_ok=True)
stage = tempfile.mkdtemp(prefix='.ext-', dir=parent)
failed = 0
try:
    tree = os.path.join(stage, 'tree')
    os.makedirs(tree)
    with concurrent.futures.ThreadPoolExecutor(args.j) as ex:
        results = sorted(ex.map(lambda k: run(k, stage), range(len(inside))))
    for k, header, rc, diags, out, cmd, nf in results:
        n = sum(len(f) for _, _, f in os.walk(out))
        status = 'FAIL' if rc or diags else ('EMPTY' if n == 0 else 'ok')
        print(f'{status:5} {rel(header)} rc={rc} clang_errors={len(diags)} '
              f'files={n} forced={nf}')
        for d in diags[:3]:
            print('      ' + d)
        if k == len(inside) - 1 or k == 0:
            print('      cmd: ' + ' '.join(cmd))
        if rc or diags:
            failed += 1
            continue
        if n:
            pg.collect(header, out, tree)
    if failed:
        pg.error(f'{failed} headers failed')
    pg.install(tree, stage, args.output_dir, args.stamp)
finally:
    shutil.rmtree(stage, ignore_errors=True)
