#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# Generate Cython .pxd declarations for a set of QEMU headers with the
# external pxdgen tool.
#
# Each header is listed in a manifest ("header=class[,flag]") together
# with a compile class.  A class names an anchor translation unit; the header
# is parsed with the preprocessor flags that compile_commands.json
# records for that anchor, so that it sees the same defines and include
# directories as the code that uses it.  The optional flag "defines"
# also makes pxdgen write the header's macros (pxdgen -f defines).
#
# --scope selects the manifest headers of one tree: "common" the headers
# outside target/, which do not depend on the target; "target" the
# headers under target/ARCH/ for --arch ARCH; "all" (the default) both,
# as one tree.
#
# With --library, a tree for an external library (glib) is generated
# instead; see main_library().
#
# pxdgen is run as a separate program; nothing from it is imported here.

import argparse
import contextlib
import glob
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile

try:
    import fcntl
except ImportError:
    fcntl = None

# Include directory options
PATH_OPTS = ('-I', '-iquote', '-isystem', '-idirafter')
# Options passed to clang with their value
PASS_OPTS = ('-U', '-include', '-imacros', '--sysroot', '-isysroot',
             '-target', '--target')
# Options of PASS_OPTS whose value is a file or directory
PASS_PATH_OPTS = ('-include', '-imacros', '--sysroot', '-isysroot')
# Options that are dropped together with their value
DROP_OPTS = ('-o', '-MF', '-MT', '-MQ', '-x')
# Flags that change predefined macros and are therefore kept
PP_FLAGS = re.compile(r'-(std=.*|m.*|O.*|f(PIE|PIC|pie|pic)|'
                      r'fstack-protector.*|fno-common|f(un)?signed-char|'
                      r'fshort-wchar|pthread)$')
# Include directory search order of the compiler
INCLUDE_ORDER = ('-iquote', '-I', '-isystem', '-idirafter')

# Manifest flags and the pxdgen options they add
FLAGS = {'defines': ['-f', 'defines']}

DIAG = re.compile(r'^\[Clang\]\.*(Error|Fatal): ')
ANSI = re.compile(r'\x1b\[[0-9;]*m')


def error(msg):
    print('pxdgen-gen: error: ' + msg, file=sys.stderr)
    sys.exit(1)


def parse_manifest(path):
    """The (header, class, flag) lines of the manifest, in order.

    The grammar is the one the pxdgen block of the top-level meson.build
    checks at configure time: blank lines and lines starting with # are
    ignored; an inline #, a line without exactly one =, an empty header
    and a header listed twice are errors.
    """
    headers = []
    seen = set()
    with open(path, encoding='utf-8') as f:
        for n, line in enumerate(f, 1):
            line = line.strip()
            if not line or line.startswith('#'):
                continue
            if '#' in line:
                error(f'{path}:{n}: inline comment')
            if line.count('=') != 1:
                error(f'{path}:{n}: expected header=class[,flag]')
            header, spec = (s.strip() for s in line.split('='))
            if not header:
                error(f'{path}:{n}: expected header=class[,flag]')
            if header in seen:
                error(f'{path}:{n}: duplicate header {header}')
            seen.add(header)
            cls, *flag = (s.strip() for s in spec.split(','))
            if len(flag) > 1:
                error(f'{path}:{n}: expected header=class[,flag]')
            headers.append((header, cls, flag[0] if flag else None))
    return headers


def parse_class(spec):
    """NAME=ANCHOR[,@OUTPUT-PREFIX][,+DEFINE...][,!DEFINE...]"""
    if '=' not in spec:
        error(f'bad --class {spec!r}')
    name, rest = spec.split('=', 1)
    anchor, *sig = rest.split(',')
    require = [s[1:] for s in sig if s.startswith('+')]
    forbid = [s[1:] for s in sig if s.startswith('!')]
    prefix = [s[1:] for s in sig if s.startswith('@')]
    if len(require) + len(forbid) + len(prefix) != len(sig) or \
       len(prefix) > 1:
        error(f'bad --class {spec!r}: expected @prefix, +define or !define')
    return name, {'anchor': anchor, 'require': require, 'forbid': forbid,
                  'prefix': prefix[0] if prefix else None}


def entry_args(entry):
    directory = entry['directory']
    if 'arguments' in entry:
        args = entry['arguments']
    else:
        args = shlex.split(entry['command'])
    out = []
    for arg in args[1:]:
        if arg.startswith('@'):
            with open(os.path.join(directory, arg[1:]),
                      encoding='utf-8') as f:
                out += shlex.split(f.read())
        else:
            out.append(arg)
    return out


def split_flags(entry, source):
    """Return (includes, defines, clang_args) for one compdb entry."""
    directory = entry['directory']
    args = entry_args(entry)
    includes = {opt: [] for opt in INCLUDE_ORDER}
    defines = []
    clang_args = []
    i = 0
    while i < len(args):
        arg = args[i]
        opt = value = None
        for o in PATH_OPTS + ('-D',) + PASS_OPTS + DROP_OPTS:
            if arg == o:
                if i + 1 >= len(args):
                    error(f'{source}: {arg} without a value')
                opt, value = o, args[i + 1]
                i += 1
                break
            if o.startswith('--') and arg.startswith(o + '='):
                opt, value = o, arg[len(o) + 1:]
                break
            if arg.startswith(o) and (len(o) == 2 or o in PATH_OPTS):
                opt, value = o, arg[len(o):]
                break
        i += 1
        if opt in PATH_OPTS:
            path = os.path.normpath(os.path.join(directory, value))
            # Meson private directories only hold files for .c sources
            if path.endswith('.p'):
                continue
            if path not in includes[opt]:
                includes[opt].append(path)
        elif opt == '-D':
            if value not in defines:
                defines.append(value)
        elif opt in PASS_OPTS:
            if opt in PASS_PATH_OPTS:
                value = os.path.normpath(os.path.join(directory, value))
            if opt.startswith('--'):
                clang_args.append(opt + '=' + value)
            else:
                clang_args += [opt, value]
        elif opt is None and PP_FLAGS.match(arg):
            if arg not in clang_args:
                clang_args.append(arg)
    return includes, defines, clang_args


class CompDB:
    def __init__(self, path):
        with open(path, encoding='utf-8') as f:
            self.entries = json.load(f)

    def flags(self, name, cls, source_root):
        """Flags of the entry compiling the anchor of class NAME.

        An anchor can be compiled more than once, for example for a
        system and a user-mode target.  Keep the entries whose output
        is in the class library and whose defines match the class; they
        must all have the same flags."""
        source = os.path.normpath(os.path.join(source_root, cls['anchor']))
        candidates = []
        found = []
        for e in self.entries:
            f = os.path.normpath(os.path.join(e['directory'], e['file']))
            if f != source:
                continue
            flags = split_flags(e, source)
            output = e.get('output', '?')
            why = class_mismatch(cls, flags[1])
            if cls['prefix'] and not output.startswith(cls['prefix']):
                why.append(f"output not under {cls['prefix']}")
            candidates.append(f"  {output}: {'; '.join(why) or 'match'}")
            if not why and flags not in found:
                found.append(flags)
        if len(found) != 1:
            what = 'no entry matches' if not found else \
                f'{len(found)} entries match'
            error(f"class {name}: {what} for {cls['anchor']} in "
                  'compile_commands.json; candidates:\n' +
                  ('\n'.join(candidates) or '  (none)'))
        return found[0]


def class_mismatch(cls, defines):
    names = {d.split('=', 1)[0] for d in defines}
    missing = [r for r in cls['require']
               if r not in (defines if '=' in r else names)]
    bad = [f for f in cls['forbid'] if f in names]
    why = []
    if missing:
        why.append(f'missing {missing}')
    if bad:
        why.append(f'forbidden {bad}')
    return why


def resource_dir(libclang):
    dirs = sorted(glob.glob(os.path.join(libclang, 'clang', '*', 'include')))
    if len(dirs) != 1:
        error(f'expected one clang resource directory under {libclang}, '
              f'found {len(dirs)}')
    return dirs[0]


def run_pxdgen(args, header, flag, flags, resdir, outdir):
    includes, defines, clang_args = flags
    srcinc = os.path.join(args.source_root, 'include')
    cmd = [args.pxdgen, '-L', args.libclang, '-x', 'c', '-j', '1',
           '-p', srcinc, '-P', srcinc,
           '-P', args.source_root, '-P', args.build_root]
    for opt in INCLUDE_ORDER:
        for path in includes[opt]:
            cmd += ['-I', path]
    cmd += ['-I', resdir]
    for d in defines:
        cmd += ['-D', d]
    cmd += ['-i', 'qemu/osdep.h']
    if flag:
        cmd += FLAGS[flag]
    for a in clang_args:
        cmd.append('--clang-arg=' + a)
    cmd += ['-o', outdir, os.path.join(args.source_root, header)]
    run_cmd(cmd, header, outdir)


def run_cmd(cmd, header, outdir):
    env = dict(os.environ, PYTHONHASHSEED='0', PYTHONDONTWRITEBYTECODE='1')
    p = subprocess.run(cmd, cwd=outdir, env=env, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, universal_newlines=True,
                       check=False)
    diags = [line for line in ANSI.sub('', p.stderr).splitlines()
             if DIAG.match(line)]
    if p.returncode != 0 or diags:
        sys.stderr.write(p.stdout + p.stderr)
        error(f'pxdgen failed on {header} (exit {p.returncode}, '
              f'{len(diags)} clang errors)\ncommand: {shlex.join(cmd)}')
    elif p.stderr.strip():
        # Warnings (the dropped-macro report) stay visible in the build
        # log; only a failure or a clang diagnostic is an error here.
        sys.stderr.write(p.stderr)


# Keys of a --library spec file; all but class can be repeated
SPEC_KEYS = ('umbrella', 'header', 'define', 'exclude', 'class')
CIMPORT = re.compile(r'^\s*(?:from\s+([\w.]+)\s+cimport\b|cimport\s+([\w.]+))')


def parse_spec(path):
    spec = {k: [] for k in SPEC_KEYS}
    with open(path, encoding='utf-8') as f:
        for n, line in enumerate(f, 1):
            line = line.strip()
            if not line or line.startswith('#'):
                continue
            key, _, value = (s.strip() for s in line.partition('='))
            if key not in spec or not value:
                error(f'{path}:{n}: expected KEY=VALUE, KEY one of '
                      f'{", ".join(SPEC_KEYS)}')
            if value not in spec[key]:
                spec[key].append(value)
    for key in ('umbrella', 'header'):
        if not spec[key]:
            error(f'{path}: no {key}')
    if len(spec['class']) != 1:
        error(f'{path}: expected one class')
    for header in spec['header']:
        if header in spec['exclude']:
            error(f'{path}: {header} is both a header and excluded')
    return spec


def under(path, root):
    return path.startswith(root.rstrip(os.sep) + os.sep)


def include_walk(clang, base, umbrellas):
    """Files reached by the umbrellas and their forced includes.

    For each umbrella U, clang -H lists every file U reaches, in first-
    inclusion order.  A file H is later parsed as the main file with
    the earlier siblings of H and of each of its ancestors force-
    included, in the same order: the context U gives H, minus any text
    of H's ancestors before their #include line.  An ancestor is never
    forced, so a "#pragma once" main file is not re-entered, and a
    forced file brings its own subtree, so a header without an include
    guard is not included twice.  A file reached by several umbrellas
    gets the context of the first.

    Return the files in first-inclusion order and, for each, the files
    to force-include."""
    order, forced_by = [], {}
    for umbrella in umbrellas:
        p = subprocess.run([clang, '-x', 'c', '-fsyntax-only', '-H'] +
                           base + [umbrella], stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, universal_newlines=True,
                           check=False)
        if p.returncode != 0:
            error(f'clang -H failed on {umbrella}:\n{p.stderr}')
        if umbrella not in forced_by:
            forced_by[umbrella] = []
            order.append(umbrella)
        seen, stack, within = [umbrella], [], {}
        for line in p.stderr.splitlines():
            m = re.match(r'^(\.+) (.*)$', line)
            if not m:
                continue
            depth, path = len(m.group(1)), os.path.normpath(m.group(2))
            del stack[depth - 1:]
            if path not in seen:
                if path not in forced_by:
                    forced_by[path] = [s for s in seen[1:]
                                       if s not in stack and
                                       within[s] <= set(stack)]
                    order.append(path)
                within[path] = set(stack)
                seen.append(path)
            stack.append(path)
    return order, forced_by


def main_library(args, classes, compdb, resdir):
    """Generate the pxd tree of an external library.

    The spec names the anchor class whose compile_commands.json entry
    provides the flags, the umbrella headers that give the library
    headers their include context, the member headers to generate (the
    output filter), extra defines and headers never to generate.

    The roots are the anchor's include directories outside the source
    and build trees that the umbrellas reach.  Each member header is
    parsed in pxdgen file mode in the context its first umbrella gives
    it (see include_walk()).  A header that is cimported by a generated
    pxd and maps to a file of the tree is generated too.  A member that
    only has macros produces no file; any clang error fails the run."""
    spec = parse_spec(args.spec)
    cls = spec['class'][0]
    if cls not in classes:
        error(f'{args.spec}: unknown class {cls}')
    includes, defines, clang_args = compdb.flags(cls, classes[cls],
                                                 args.source_root)
    ext = [p for o in INCLUDE_ORDER for p in includes[o]
           if not under(p, args.source_root) and
           not under(p, args.build_root)]
    clang = os.path.join(os.path.dirname(os.path.normpath(args.libclang)),
                         'bin', 'clang')
    if not os.access(clang, os.X_OK):
        error(f'{clang} not found; it is used to list the umbrella includes')

    umbrellas = []
    for name in spec['umbrella']:
        path = next((os.path.join(r, name) for r in ext
                     if os.path.isfile(os.path.join(r, name))), None)
        if path is None:
            error(f'{args.spec}: umbrella {name} not found in {ext}')
        umbrellas.append(path)
    base = []
    for opt in INCLUDE_ORDER:
        for path in includes[opt]:
            base += [opt, path]
    base += ['-D' + d for d in defines] + clang_args
    order, forced_by = include_walk(clang, base, umbrellas)
    roots = [r for r in ext if any(under(p, r) for p in order)]

    def rel(path):
        root = max((r for r in roots if under(path, r)), key=len,
                   default=None)
        return os.path.relpath(path, root) if root else None

    reached = {rel(p): p for p in order if rel(p) is not None}
    modules = {os.path.splitext(r)[0].replace('-', '_').replace('/', '.'): r
               for r in reached}
    tops = {m.split('.')[0] for m in modules}
    for header in spec['header']:
        if header not in reached:
            error(f'{args.spec}: {header} is not reached by the umbrellas')

    def cmd_for(header, out):
        path = reached[header]
        cmd = [args.pxdgen, '-L', args.libclang, '-x', 'c', '-j', '1',
               '-p', roots[0]]
        for r in roots:
            cmd += ['-P', r]
        for opt in INCLUDE_ORDER:
            for p in includes[opt]:
                cmd += ['-I', p]
        cmd += ['-I', resdir]
        for d in defines + spec['define']:
            cmd += ['-D', d]
        for prev in forced_by[path]:
            if rel(prev) is not None:
                cmd += ['-i', rel(prev)]
        for a in clang_args:
            cmd.append('--clang-arg=' + a)
        return cmd + ['-o', out, path]

    with staging(args.output_dir) as (stage, tree):
        todo, done = list(spec['header']), []
        while todo:
            header = todo.pop(0)
            if header in done:
                continue
            done.append(header)
            out = os.path.join(stage, str(len(done)))
            os.makedirs(out)
            run_cmd(cmd_for(header, out), header, out)
            for f in collect(header, out, tree, allow_empty=True):
                with open(os.path.join(tree, f), encoding='utf-8') as fh:
                    # A tree file a generated pxd cimports is generated
                    # too; D15's local re-declarations do not today.
                    for line in fh:
                        m = CIMPORT.match(line)
                        module = m and (m.group(1) or m.group(2))
                        if not module or module.split('.')[0] not in tops:
                            continue
                        need = modules.get(module)
                        if need is None or need in spec['exclude']:
                            error(f'{f} cimports {module}, which is not '
                                  'a generated file of the tree')
                        todo.append(need)
        install(tree, stage, args.output_dir, args.stamp)


# The --scope values
SCOPES = ('all', 'common', 'target')


def in_scope(header, scope, arch):
    """Whether a manifest header belongs to the tree of SCOPE."""
    if not header.startswith('target/'):
        return scope != 'target'
    return scope != 'common' and header.startswith('target/' + arch + '/')


def manifest_headers(manifest, scope, arch, classes):
    """The (header, class, flag) entries of the manifest in scope."""
    headers = []
    for header, cls, flag in parse_manifest(manifest):
        if not in_scope(header, scope, arch):
            continue
        if cls not in classes:
            error(f'{header}: unknown class {cls}')
        if flag is not None and flag not in FLAGS:
            error(f'{header}: unknown flag {flag}')
        headers.append((header, cls, flag))
    if not headers:
        error(f'{manifest}: no header in scope {scope}' +
              (f' for arch {arch}' if arch else ''))
    return headers


def main():
    ap = argparse.ArgumentParser(
        description='Generate Cython .pxd files with pxdgen')
    ap.add_argument('--pxdgen', required=True, help='pxdgen program')
    ap.add_argument('--libclang', required=True,
                    help='directory containing libclang')
    ap.add_argument('--compdb', required=True,
                    help='compile_commands.json')
    ap.add_argument('--manifest',
                    help='header=class[,flag] manifest (QEMU headers)')
    ap.add_argument('--library',
                    help='name of an external library tree (needs --spec)')
    ap.add_argument('--spec',
                    help='key=value specification of the --library tree')
    ap.add_argument('--source-root', required=True)
    ap.add_argument('--build-root', required=True)
    ap.add_argument('--scope', choices=SCOPES, default='all',
                    help='manifest headers to generate: outside target/ '
                    '(common), under target/ARCH/ (target) or both (all)')
    ap.add_argument('--arch',
                    help='target base architecture (target/ARCH/ headers)')
    ap.add_argument('--class', dest='classes', action='append', default=[],
                    metavar='NAME=ANCHOR[,+DEF][,!DEF]')
    ap.add_argument('--output-dir', required=True)
    ap.add_argument('--stamp', required=True,
                    help='file receiving the sha256 list of the tree')
    args = ap.parse_args()

    args.source_root = os.path.abspath(args.source_root)
    args.build_root = os.path.abspath(args.build_root)
    if not os.path.isabs(args.libclang):
        error(f'--libclang must be an absolute path: {args.libclang}')
    if args.library:
        if not args.spec or args.manifest or args.arch or \
           args.scope != 'all':
            error('--library needs --spec and takes no --manifest, '
                  '--arch or --scope')
    elif not args.manifest or args.spec:
        error('--manifest is required without --library')
    elif args.scope == 'common' and args.arch:
        error('--scope common takes no --arch')
    elif args.scope != 'common' and not args.arch:
        error(f'--scope {args.scope} requires --arch')
    classes = dict(parse_class(c) for c in args.classes)
    compdb = CompDB(args.compdb)
    resdir = resource_dir(args.libclang)
    if args.library:
        main_library(args, classes, compdb, resdir)
        return

    headers = manifest_headers(args.manifest, args.scope, args.arch, classes)

    with staging(args.output_dir) as (stage, tree):
        for n, (header, cls, flag) in enumerate(headers):
            flags = compdb.flags(cls, classes[cls], args.source_root)
            out = os.path.join(stage, str(n))
            os.makedirs(out)
            run_pxdgen(args, header, flag, flags, resdir, out)
            collect(header, out, tree)
        install(tree, stage, args.output_dir, args.stamp)


@contextlib.contextmanager
def staging(output_dir):
    """A staging directory beside output_dir, holding an empty tree."""
    parent = os.path.dirname(os.path.abspath(output_dir)) or '.'
    os.makedirs(parent, exist_ok=True)
    # Remove the staging directory when ninja is interrupted
    signal.signal(signal.SIGTERM, lambda signum, frame: sys.exit(1))
    stage = tempfile.mkdtemp(
        prefix='.' + os.path.basename(output_dir) + '-', dir=parent)
    try:
        tree = os.path.join(stage, 'tree')
        os.makedirs(tree)
        yield stage, tree
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def collect(header, out, tree, allow_empty=False):
    """Move one header's output into the tree; return the files moved."""
    produced = []
    for d, _, files in os.walk(out):
        for f in files:
            rel = os.path.relpath(os.path.join(d, f), out)
            dst = os.path.join(tree, rel)
            if os.path.exists(dst):
                error(f'{header}: {rel} already generated')
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            os.rename(os.path.join(d, f), dst)
            produced.append(rel)
    if not produced and not allow_empty:
        error(f'pxdgen wrote nothing for {header}')
    return produced


@contextlib.contextmanager
def locked(path):
    """Serialize concurrent runs replacing the same output."""
    with open(path, 'w', encoding='utf-8') as f:
        if fcntl:
            fcntl.flock(f, fcntl.LOCK_EX)
        yield


def install(tree, stage, output_dir, stamp):
    """Replace output_dir with tree and write the stamp."""
    sums = []
    for d, _, files in os.walk(tree):
        for f in files:
            path = os.path.join(d, f)
            with open(path, 'rb') as fh:
                digest = hashlib.sha256(fh.read()).hexdigest()
            sums.append((os.path.relpath(path, tree), digest))
    with locked(output_dir + '.lock'):
        if os.path.exists(output_dir):
            os.rename(output_dir, os.path.join(stage, 'old'))
        os.rename(tree, output_dir)
        with open(stamp + '.tmp', 'w', encoding='utf-8') as f:
            for rel, digest in sorted(sums):
                f.write(f'{digest}  {rel}\n')
        os.replace(stamp + '.tmp', stamp)


if __name__ == '__main__':
    main()
